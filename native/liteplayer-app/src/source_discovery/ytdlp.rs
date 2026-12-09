//! Public YouTube search and native audio resolution via the system yt-dlp.
use super::*;
use rustix::fs::{OFlags, fcntl_setfl};
use rustix::process::{Pid, Signal, kill_process_group};
use serde_json::Value;
use std::{
    io::{ErrorKind, Read},
    os::unix::process::CommandExt,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

const RESULTS: usize = 5;
const MAX_OUTPUT: usize = 1024 * 1024;
const TIMEOUT: Duration = Duration::from_secs(18);
const CANCELLED: &str = "Source discovery cancelled.";

pub(super) struct YtDlp;

/// Test-only (feature `link-fixtures`): the raw stream URL yt-dlp returns.
#[cfg(feature = "link-fixtures")]
pub(super) fn fixture_stream_url(video_id: &str, permission: &NetworkPermission) -> Result<String, String> {
    let link = watch_url(video_id).ok_or("Invalid YouTube result.")?;
    let mut command = command();
    command.args(["--no-playlist", "--format", "bestaudio[protocol=https][ext=m4a]", "--", &link]);
    let data = run_with(command, permission, &Cancellation::default())?;
    stream_url(&data).map(str::to_owned).ok_or_else(|| "no compatible audio".into())
}

/// Resolve a fresh stream URL for a queued YouTube video ID, bound to the
/// yt-dlp provider's network slot. Fails while the provider or network is off.
pub(super) fn refresh(
    video_id: &str,
    slot: &NetworkSlot,
    cancel: &Cancellation,
) -> Result<OnlineSource, String> {
    let permission = slot
        .permission()
        .ok_or("Turn on the network and the YouTube (yt-dlp) source to play this track.")?;
    let id = CandidateId {
        provider: Provider::YtDlp,
        locator: video_id.into(),
    };
    let (_, mut source) = YtDlp::resolve_with(&id, &permission, cancel)?;
    source.request = source.request.with_slot(slot.clone());
    Ok(source)
}

fn command() -> Command {
    let mut command = Command::new("yt-dlp");
    command
        .env_clear()
        .env(
            "PATH",
            std::env::var_os("PATH").unwrap_or_else(|| "/usr/bin:/bin".into()),
        )
        .env("LANG", "C.UTF-8")
        .args([
            "--ignore-config",
            "--no-plugin-dirs",
            "--no-cookies",
            "--no-cookies-from-browser",
            "--no-cache-dir",
            "--no-mark-watched",
            "--no-remote-components",
            "--js-runtimes",
            "node",
            "--proxy",
            "",
            "--use-extractors",
            "youtube:search,youtube",
            "--socket-timeout",
            "6",
            "--retries",
            "0",
            "--extractor-retries",
            "0",
            "--simulate",
            "--dump-single-json",
        ]);
    command
}

fn capture(
    mut command: Command,
    timeout: Duration,
    cancelled: impl Fn() -> bool,
) -> Result<Value, String> {
    if cancelled() {
        return Err(CANCELLED.into());
    }
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
        .map_err(|error| match error.kind() {
            ErrorKind::NotFound => "Install yt-dlp and restart LitePlayer to use YouTube search.",
            _ => "Could not start yt-dlp.",
        })?;
    let mut reaped = false;
    let result = (|| -> Result<Value, String> {
        let mut output = child.stdout.take().ok_or("Could not read yt-dlp output.")?;
        fcntl_setfl(&output, OFlags::NONBLOCK).map_err(|_| "Could not read yt-dlp output.")?;
        let mut bytes = Vec::new();
        let mut buffer = [0; 8192];
        let deadline = Instant::now() + timeout;
        let mut eof = false;
        loop {
            if cancelled() {
                return Err(CANCELLED.into());
            }
            if Instant::now() >= deadline {
                return Err(
                    "yt-dlp timed out. Try again or open the result in your browser.".into(),
                );
            }
            if !eof {
                match output.read(&mut buffer) {
                    Ok(0) => eof = true,
                    Ok(count) if bytes.len() + count <= MAX_OUTPUT => {
                        bytes.extend_from_slice(&buffer[..count]);
                        continue;
                    }
                    Ok(_) => return Err("yt-dlp returned too much data.".into()),
                    Err(error) if error.kind() == ErrorKind::Interrupted => continue,
                    Err(error) if error.kind() == ErrorKind::WouldBlock => {}
                    Err(_) => return Err("Could not read yt-dlp output.".into()),
                }
            }
            if eof
                && let Some(status) = child.try_wait().map_err(|_| "Could not wait for yt-dlp.")?
            {
                reaped = true;
                return if status.success() {
                    serde_json::from_slice(&bytes)
                        .map_err(|_| "yt-dlp returned invalid metadata.".into())
                } else {
                    Err("yt-dlp could not access YouTube or find compatible audio.".into())
                };
            }
            thread::sleep(Duration::from_millis(20));
        }
    })();
    if result.is_err() && !reaped {
        // yt-dlp can start a JavaScript runtime. Stop its process group too.
        let _ = kill_process_group(Pid::from_child(&child), Signal::KILL);
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}

fn run(command: Command, context: &ProviderContext<'_>) -> Result<Value, String> {
    run_with(command, context.online(Provider::YtDlp)?, context.cancel)
}

fn run_with(
    command: Command,
    permit: &NetworkPermission,
    cancel: &Cancellation,
) -> Result<Value, String> {
    capture(command, TIMEOUT, || cancel.cancelled() || !permit.allowed())
}

fn text(value: &Value, key: &str) -> String {
    value[key]
        .as_str()
        .unwrap_or_default()
        .chars()
        .filter(|c| !c.is_control())
        .take(400)
        .collect::<String>()
        .trim()
        .to_owned()
}

fn watch_url(id: &str) -> Option<String> {
    catalogs::identifier(Provider::YtDlp, id)
        .then(|| format!("https://www.youtube.com/watch?v={id}"))
}

fn candidate(value: &Value) -> Option<Candidate> {
    if value["is_live"].as_bool() == Some(true)
        || matches!(
            value["live_status"].as_str(),
            Some("is_live" | "is_upcoming")
        )
        || matches!(
            value["availability"].as_str(),
            Some("private" | "needs_auth" | "subscriber_only" | "premium_only")
        )
    {
        return None;
    }
    let id = value["id"].as_str()?;
    let link = watch_url(id)?;
    let track = text(value, "track");
    let title = if track.is_empty() {
        text(value, "title")
    } else {
        track
    };
    if title.is_empty() {
        return None;
    }
    let mut artists: Vec<_> = value["artists"]
        .as_array()
        .into_iter()
        .flatten()
        .take(16)
        .filter_map(Value::as_str)
        .map(|name| {
            name.chars()
                .filter(|c| !c.is_control())
                .take(150)
                .collect::<String>()
        })
        .filter(|name| !name.trim().is_empty())
        .collect();
    let artist = text(value, "artist");
    if artists.is_empty() && !artist.is_empty() {
        artists.push(artist);
    }
    Some(Candidate {
        id: CandidateId {
            provider: Provider::YtDlp,
            locator: id.into(),
        },
        metadata: RecordingMetadata {
            title,
            artists,
            album: text(value, "album"),
            year: value["release_year"]
                .as_u64()
                .filter(|year| (1000..=9999).contains(year))
                .map(|year| year.to_string())
                .unwrap_or_default(),
            duration_ms: value["duration"]
                .as_f64()
                .filter(|seconds| *seconds > 0.0 && *seconds < i64::MAX as f64 / 1000.0)
                .map(|seconds| (seconds * 1000.0).round() as i64),
            isrc: liteplayer_library::normalize_isrc(&text(value, "isrc")),
        },
        subtitle: text(value, "channel"),
        access: Availability::NeedsCheck,
        local_item: None,
        link: Some(link),
        confirmed: false,
        rating: Ranked::Unverified,
    })
}

fn stream_url(value: &Value) -> Option<&str> {
    let format = value["requested_downloads"]
        .as_array()
        .and_then(|downloads| downloads.first())
        .unwrap_or(value);
    let raw = format["url"].as_str()?;
    let url = url::Url::parse(raw).ok()?;
    let host = url.host_str()?;
    (format["protocol"].as_str() == Some("https")
        && format["ext"].as_str() == Some("m4a")
        && format["vcodec"].as_str() == Some("none")
        && url.scheme() == "https"
        && url.username().is_empty()
        && url.password().is_none()
        && url.port_or_known_default() == Some(443)
        && (host == "googlevideo.com" || host.ends_with(".googlevideo.com")))
    .then_some(raw)
}

impl YtDlp {
    fn resolve(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<(Candidate, OnlineSource), String> {
        Self::resolve_with(id, context.online(Provider::YtDlp)?, context.cancel)
    }

    fn resolve_with(
        id: &CandidateId,
        permission: &NetworkPermission,
        cancel: &Cancellation,
    ) -> Result<(Candidate, OnlineSource), String> {
        let link = watch_url(&id.locator)
            .filter(|_| id.provider == Provider::YtDlp)
            .ok_or("Invalid YouTube result.")?;
        let mut command = command();
        command.args([
            "--no-playlist",
            "--format",
            "bestaudio[protocol=https][ext=m4a]",
            "--",
            &link,
        ]);
        let data = run_with(command, permission, cancel)?;
        let mut candidate = candidate(&data)
            .filter(|row| row.id == *id)
            .ok_or("YouTube did not return the selected public recording.")?;
        let url = stream_url(&data)
            .ok_or("This YouTube result has no compatible HTTPS audio. Open it in the browser.")?;
        if !permission.allowed() {
            return Err("Network access is disabled.".into());
        }
        let mut source = DirectHttps(permission.clone())
            .resolve(&url.to_owned(), cancel)
            .map_err(|_| "Could not authorize the YouTube audio stream.")?;
        source.youtube = Some(YouTubeLink {
            video_id: id.locator.clone(),
            expires: link_expiry(url),
        });
        let probe_cancel = cancel.clone();
        let duration =
            probe_audio(&source.request, move || probe_cancel.cancelled()).map_err(http_message)?;
        candidate.metadata.duration_ms = duration.or(candidate.metadata.duration_ms);
        candidate.access = Availability::Embedded;
        Ok((candidate, source))
    }
}

impl MusicProvider for YtDlp {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String> {
        let Some(track) = context.recording() else {
            return Ok(vec![]);
        };
        let text: String = format!("{} {}", track.artists.join(" "), track.title)
            .chars()
            .filter(|c| !c.is_control())
            .take(240)
            .collect();
        if text.trim().is_empty() {
            return Ok(vec![]);
        }
        let target = format!("ytsearch{RESULTS}:{}", text.trim());
        let mut command = command();
        command.args(["--flat-playlist", "--", &target]);
        let data = run(command, context)?;
        Ok(data["entries"]
            .as_array()
            .into_iter()
            .flatten()
            .take(RESULTS)
            .filter_map(candidate)
            .map(|mut row| {
                if context.query.is_none() {
                    row.rating = catalogs::catalog_rank(track, &row);
                }
                row
            })
            .collect())
    }

    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String> {
        self.resolve(id, context).map(|(candidate, _)| candidate)
    }

    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String> {
        let (actual, mut source) = self.resolve(&candidate.id, context)?;
        source.request = source
            .request
            .with_slot(context.grants.slots[Provider::YtDlp as usize].clone());
        Ok(remote_playback(source, actual.metadata))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn search_entries_are_public_youtube_candidates_until_audio_is_checked() {
        let mut raw = json!({
            "id": "abcDEF_1234",
            "title": "Band - Song (Official Audio)",
            "channel": "Band - Topic",
            "duration": 180.5,
            "url": "https://example.com/ignored",
        });
        let found = candidate(&raw).unwrap();
        assert!(found.checkable());
        assert!(!found.playable());
        assert!(!found.confirmable());
        assert_eq!(
            found.browser_link(),
            Some("https://www.youtube.com/watch?v=abcDEF_1234")
        );
        assert_eq!(found.metadata.duration_ms, Some(180500));

        let track = RecordingMetadata {
            title: "Song".into(),
            artists: vec!["Band".into()],
            album: "Album".into(),
            duration_ms: Some(180500),
            ..Default::default()
        };
        assert_eq!(catalogs::catalog_rank(&track, &found), Ranked::Unverified);
        raw["artist"] = json!("Band");
        raw["album"] = json!("Album");
        assert_eq!(
            catalogs::catalog_rank(&track, &candidate(&raw).unwrap()),
            Ranked::Exact
        );
        raw["title"] = json!("Band - Song [Audio]");
        assert_eq!(
            catalogs::catalog_rank(&track, &candidate(&raw).unwrap()),
            Ranked::Exact
        );
        raw["title"] = json!("Band - Song (Live)");
        assert_eq!(
            catalogs::catalog_rank(&track, &candidate(&raw).unwrap()),
            Ranked::Different
        );
        raw["availability"] = json!("needs_auth");
        assert!(candidate(&raw).is_none());
        assert!(watch_url("https://example.com").is_none());
    }

    #[test]
    fn stream_requires_compatible_audio_and_a_youtube_cdn_host() {
        let mut data = json!({
            "requested_downloads": [{"url":"https://r1.googlevideo.com/videoplayback?expire=100",
            "ext":"m4a", "protocol":"https", "vcodec":"none"}]
        });
        assert!(stream_url(&data).is_some());
        data["requested_downloads"][0]["url"] =
            json!("https://googlevideo.com.example/videoplayback");
        assert!(stream_url(&data).is_none());
        data["requested_downloads"][0]["url"] = json!("https://r1.googlevideo.com/videoplayback");
        data["requested_downloads"][0]["protocol"] = json!("m3u8_native");
        assert!(stream_url(&data).is_none());
    }

    #[test]
    fn subprocess_output_is_bounded_and_cancellation_ends_the_worker() {
        let mut valid = Command::new("/usr/bin/printf");
        valid.arg("{\"entries\":[]}");
        assert_eq!(
            capture(valid, Duration::from_secs(2), || false).unwrap(),
            json!({"entries":[]})
        );

        let mut floods = Command::new("/usr/bin/head");
        floods.args(["-c", "1048577", "/dev/zero"]);
        assert!(
            capture(floods, Duration::from_secs(2), || false)
                .unwrap_err()
                .contains("too much")
        );

        let mut waiting = Command::new("/usr/bin/sleep");
        waiting.arg("30");
        let start = Instant::now();
        assert_eq!(
            capture(waiting, Duration::from_secs(2), || start.elapsed()
                > Duration::from_millis(25)),
            Err(CANCELLED.into())
        );
    }
}
