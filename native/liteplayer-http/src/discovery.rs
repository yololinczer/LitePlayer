//! Bounded public HTTPS metadata access and audio probing for Source Discovery.
use crate::{
    AuthorizedRemoteRequest, HttpByteSource, HttpFailure, HttpFailureKind as Kind,
    NetworkPermission,
};
use liteplayer_ffmpeg::{MediaByteSource, SourceRead};
use reqwest::{Client, Url, header::HeaderMap};
use std::{
    io::{self, Write},
    sync::Arc,
    time::{Duration, Instant},
};

const DEADLINE: Duration = Duration::from_secs(8);
const MAX_RESPONSE: usize = 1024 * 1024;

pub struct PublicHttp(Client);

impl PublicHttp {
    pub fn new() -> Result<Self, HttpFailure> {
        Client::builder()
            .https_only(true)
            .no_proxy()
            .dns_resolver(Arc::new(crate::worker::PublicDns))
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(3))
            .timeout(DEADLINE)
            .pool_max_idle_per_host(0)
            .build()
            .map(Self)
            .map_err(|_| HttpFailure::new(Kind::Connect))
    }

    pub async fn get(
        &self,
        url: Url,
        headers: HeaderMap,
        permission: &NetworkPermission,
        cancelled: impl Fn() -> bool,
    ) -> Result<Vec<u8>, HttpFailure> {
        if !permission.allowed() || cancelled() {
            return Err(HttpFailure::new(Kind::Cancelled));
        }
        let url = crate::request::validate_url(url)?;
        if !crate::session::allowed(&url, &crate::RemoteAccessPolicy::TrustedHttpsOrigin) {
            return Err(HttpFailure::new(Kind::InvalidRequest));
        }
        let watch_cancel = async {
            while !cancelled() {
                tokio::time::sleep(Duration::from_millis(25)).await;
            }
        };
        let fetch = async {
            let mut response = self
                .0
                .get(url)
                .headers(headers)
                .send()
                .await
                .map_err(classify)?;
            if !response.status().is_success() {
                let status = response.status().as_u16();
                let kind = match status {
                    401 | 403 => Kind::Authorization,
                    404 => Kind::NotFound,
                    429 => Kind::RateLimited,
                    500..=599 => Kind::Server,
                    _ => Kind::HttpStatus,
                };
                return Err(HttpFailure {
                    kind,
                    status: Some(status),
                });
            }
            let mut body = Vec::new();
            while let Some(chunk) = response.chunk().await.map_err(classify)? {
                if chunk.len() > MAX_RESPONSE.saturating_sub(body.len()) {
                    return Err(HttpFailure::new(Kind::Protocol));
                }
                body.extend_from_slice(&chunk);
            }
            Ok(body)
        };
        tokio::select! {
            biased;
            _ = permission.revoked() => Err(HttpFailure::new(Kind::Cancelled)),
            _ = watch_cancel => Err(HttpFailure::new(Kind::Cancelled)),
            result = fetch => result,
        }
    }
}

fn classify(error: reqwest::Error) -> HttpFailure {
    HttpFailure::new(if error.is_timeout() {
        Kind::Timeout
    } else if error.is_connect() {
        Kind::Connect
    } else {
        Kind::BodyRead
    })
}

/// Copy an explicitly authorized audio file through the same restricted HTTPS
/// transport as playback. The caller stages the output until it is validated.
pub fn copy_audio(
    request: &AuthorizedRemoteRequest,
    output: &mut impl Write,
    cancelled: impl Fn() -> bool + 'static,
) -> io::Result<()> {
    const MAX_FILE: u64 = 128 * 1024 * 1024;
    let deadline = Instant::now() + Duration::from_secs(90);
    let permit = request.clone();
    let mut source = HttpByteSource::open_cancellable(request.transport(), move || {
        cancelled() || !permit.permitted() || Instant::now() >= deadline
    })
    .map_err(io::Error::other)?;
    let expected = source
        .length()
        .map_err(|_| io::Error::other("Could not read audio length."))?;
    if expected.is_some_and(|size| size == 0 || size > MAX_FILE) {
        return Err(io::Error::other("Audio file is empty or exceeds 128 MiB."));
    }
    let mut buffer = [0; 64 * 1024];
    let mut written = 0;
    loop {
        match source.read(&mut buffer) {
            SourceRead::Data(count) => {
                written += count as u64;
                if written > MAX_FILE {
                    return Err(io::Error::other("Audio file exceeds 128 MiB."));
                }
                output.write_all(&buffer[..count])?;
            }
            SourceRead::Eof if written > 0 && expected.is_none_or(|size| size == written) => {
                return Ok(());
            }
            SourceRead::Cancelled => {
                return Err(io::Error::other("Audio transfer cancelled or timed out."));
            }
            _ => return Err(io::Error::other("Audio transfer did not complete.")),
        }
    }
}

pub fn probe_audio(
    request: &AuthorizedRemoteRequest,
    cancelled: impl Fn() -> bool + 'static,
) -> Result<Option<i64>, HttpFailure> {
    let deadline = Instant::now() + DEADLINE;
    let permit = request.clone();
    let should_cancel = move || cancelled() || !permit.permitted() || Instant::now() >= deadline;
    // Use the identical restricted FFmpeg input and byte transport as playback.
    let transport = request.transport();
    let observer = transport.observer();
    let result = (|| {
        let source = HttpByteSource::open_cancellable(transport, should_cancel)?;
        let input = liteplayer_ffmpeg::InputContext::open_audio_source(source)
            .map_err(|_| HttpFailure::new(Kind::Protocol))?;
        let stream = input
            .select_audio()
            .map_err(|_| HttpFailure::new(Kind::Protocol))?;
        liteplayer_ffmpeg::AudioDecoder::from_stream(&input, stream)
            .map_err(|_| HttpFailure::new(Kind::Protocol))?;
        Ok(input
            .media_info()
            .duration
            .and_then(|time| i64::try_from(time.as_millis()).ok()))
    })();
    result.map_err(|failure| {
        if !request.permitted() {
            HttpFailure::new(Kind::Cancelled)
        } else if Instant::now() >= deadline {
            HttpFailure::new(Kind::Timeout)
        } else {
            observer
                .snapshot()
                .and_then(|stats| stats.failure)
                .unwrap_or(failure)
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn download_copies_the_complete_authorized_body() {
        use crate::{HttpSourceRequest, RemoteAccessPolicy};
        use std::{
            io::{BufRead, BufReader},
            net::TcpListener,
        };

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let body = vec![0x9a; 96 * 1024];
        let payload = body.clone();
        let worker = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket.set_read_timeout(Some(DEADLINE)).unwrap();
            let mut reader = BufReader::new(&socket);
            loop {
                let mut line = String::new();
                assert_ne!(reader.read_line(&mut line).unwrap(), 0);
                if line == "\r\n" {
                    break;
                }
            }
            write!(
                socket,
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                payload.len()
            )
            .unwrap();
            socket.write_all(&payload).unwrap();
        });
        let permission = NetworkPermission::default();
        let request = AuthorizedRemoteRequest::new(
            HttpSourceRequest::new(&format!("http://{addr}/file.flac")).unwrap(),
            RemoteAccessPolicy::OwnedLoopback,
        )
        .unwrap()
        .with_permission(permission.clone())
        .unwrap();
        let mut output = Vec::new();
        copy_audio(&request, &mut output, || false).unwrap();
        worker.join().unwrap();
        assert_eq!(output, body);

        permission.revoke();
        let mut output = Vec::new();
        assert!(copy_audio(&request, &mut output, || false).is_err());
        assert!(output.is_empty());
    }

    #[test]
    fn archive_download_redirect_is_limited_to_public_archive_https() {
        use crate::{RemoteAccessPolicy, session::redirect_allowed};
        let source = Url::parse("https://archive.org/download/item/audio.flac").unwrap();
        let cdn = Url::parse("https://ia800000.us.archive.org/item/audio.flac").unwrap();
        assert!(redirect_allowed(
            &source,
            &cdn,
            &RemoteAccessPolicy::InternetArchive
        ));
        assert!(!redirect_allowed(
            &source,
            &cdn,
            &RemoteAccessPolicy::TrustedHttpsOrigin
        ));
        for target in [
            "http://cdn.archive.org/audio",
            "https://archive.org:3389/audio",
            "https://archive.org.example.com/audio",
            "https://127.0.0.1/audio",
        ] {
            assert!(!redirect_allowed(
                &source,
                &Url::parse(target).unwrap(),
                &RemoteAccessPolicy::InternetArchive
            ));
        }
    }

    #[tokio::test(flavor = "current_thread")]
    async fn discovery_rejects_private_targets_and_revocation_before_connecting() {
        let client = PublicHttp::new().unwrap();
        let grant = NetworkPermission::default();
        for url in [
            "http://example.com/metadata",
            "https://127.0.0.1/metadata",
            "https://169.254.169.254/metadata",
            "https://100.64.0.1/metadata",
            "https://[::ffff:10.0.0.1]/metadata",
            "https://device.local/metadata",
            "https://user:password@example.com/metadata",
        ] {
            let result = client
                .get(Url::parse(url).unwrap(), HeaderMap::new(), &grant, || false)
                .await;
            assert_eq!(result.unwrap_err().kind, Kind::InvalidRequest);
        }
        let url = Url::parse("https://example.com/metadata").unwrap();
        let result = client
            .get(url.clone(), HeaderMap::new(), &grant, || true)
            .await;
        assert_eq!(result.unwrap_err().kind, Kind::Cancelled);
        grant.revoke();
        let result = client.get(url, HeaderMap::new(), &grant, || false).await;
        assert_eq!(result.unwrap_err().kind, Kind::Cancelled);
    }
}
