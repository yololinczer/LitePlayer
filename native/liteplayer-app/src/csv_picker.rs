//! Native Linux CSV selection through the desktop's file chooser portal.
use futures_lite::StreamExt;
use liteplayer_library::Cancellation;
use std::{
    collections::HashMap,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};
use zbus::{
    Connection, Proxy,
    zvariant::{OwnedObjectPath, OwnedValue, Value},
};

const SERVICE: &str = "org.freedesktop.portal.Desktop";
const DESKTOP: &str = "/org/freedesktop/portal/desktop";
const REQUEST: &str = "org.freedesktop.portal.Request";
const TIMEOUT: Duration = Duration::from_secs(8);
static NEXT_REQUEST: AtomicU64 = AtomicU64::new(0);

pub(crate) fn choose_csv(cancel: &Cancellation) -> Result<Option<PathBuf>, String> {
    if cancel.cancelled() {
        return Ok(None);
    }
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_time()
        .build()
        .map_err(|_| "Could not start the file chooser.")?;
    runtime.block_on(choose_csv_from_portal(cancel))
}

async fn cancelled(cancel: &Cancellation) {
    while !cancel.cancelled() {
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

async fn choose_csv_from_portal(cancel: &Cancellation) -> Result<Option<PathBuf>, String> {
    let unavailable = "System file chooser unavailable. Enter the CSV path and choose Preview.";
    let opening = async {
        let connection = Connection::session().await?;
        let sender = connection.unique_name().ok_or(zbus::Error::Failure(
            "Session bus has no unique name".into(),
        ))?;
        let sender = sender.as_str().trim_start_matches(':').replace('.', "_");
        let token = format!(
            "liteplayer_csv_{}",
            NEXT_REQUEST.fetch_add(1, Ordering::Relaxed)
        );
        let handle = format!("{DESKTOP}/request/{sender}/{token}");
        let request =
            Proxy::new_owned(connection.clone(), SERVICE, handle.clone(), REQUEST).await?;
        // Subscribe before OpenFile to receive even an immediate cancellation.
        let response = request.receive_signal("Response").await?;
        let picker = Proxy::new(
            &connection,
            SERVICE,
            DESKTOP,
            "org.freedesktop.portal.FileChooser",
        )
        .await?;
        let filters = vec![("CSV files", vec![(0u32, "*.csv"), (0u32, "*.CSV")])];
        let options = HashMap::from([
            ("handle_token", Value::new(token.as_str())),
            ("filters", Value::new(filters)),
            ("multiple", Value::new(false)),
        ]);
        let actual_handle: OwnedObjectPath = picker
            .call("OpenFile", &("", "Import playlist CSV", options))
            .await?;
        if actual_handle.as_str() != handle {
            let old_request = Proxy::new(&connection, SERVICE, actual_handle, REQUEST).await?;
            let _: () = old_request.call("Close", &()).await?;
            return Err(zbus::Error::Failure(
                "Unexpected chooser request handle".into(),
            ));
        }
        Ok::<_, zbus::Error>((request, response))
    };
    let (request, mut response) = tokio::select! {
        biased;
        _ = cancelled(cancel) => return Ok(None),
        result = tokio::time::timeout(TIMEOUT, opening) => {
            result.map_err(|_| unavailable)?.map_err(|_| unavailable)?
        }
    };
    tokio::select! {
        biased;
        _ = cancelled(cancel) => {
            let _ = tokio::time::timeout(Duration::from_millis(500), request.call::<_, _, ()>("Close", &())).await;
            Ok(None)
        }
        signal = response.next() => {
            let message = signal.ok_or(unavailable)?;
            let (status, data): (u32, HashMap<String, OwnedValue>) =
                message.body().deserialize().map_err(|_| unavailable)?;
            if status == 1 {
                return Ok(None);
            }
            if status != 0 {
                return Err(unavailable.into());
            }
            let uris = data.get("uris").and_then(|value| value.try_clone().ok())
                .and_then(|value| Vec::<String>::try_from(value).ok())
                .ok_or("No CSV file was selected.")?;
            parse_selection(&uris)
        }
    }
}

fn parse_selection(uris: &[String]) -> Result<Option<PathBuf>, String> {
    let [uri] = uris else {
        return Err("Choose one CSV file.".into());
    };
    let path = url::Url::parse(uri)
        .ok()
        .and_then(|url| url.to_file_path().ok())
        .filter(|path| {
            path.extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("csv"))
        })
        .ok_or("Choose a local .csv file.")?;
    Ok(Some(path))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn portal_selection_accepts_encoded_csv_paths_and_rejects_other_inputs() {
        let result = parse_selection(&["file:///tmp/Liked%20Songs.CsV".into()]).unwrap();
        assert_eq!(result, Some(PathBuf::from("/tmp/Liked Songs.CsV")));
        for input in [
            vec![],
            vec!["https://example.com/a.csv".into()],
            vec!["file://example.com/a.csv".into()],
            vec!["file:///tmp/a.m3u".into()],
            vec!["file:///tmp/a.csv".into(), "file:///tmp/b.csv".into()],
        ] {
            assert!(parse_selection(&input).is_err());
        }
    }

    #[test]
    fn cancelled_selection_does_not_open_the_bus() {
        let cancel = Cancellation::default();
        cancel.cancel();
        assert_eq!(choose_csv(&cancel).unwrap(), None);
    }
}
