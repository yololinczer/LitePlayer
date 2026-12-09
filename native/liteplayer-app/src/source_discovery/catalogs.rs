use super::{
    Availability, Candidate, CandidateId, MusicProvider, Playback, Provider, ProviderContext,
    Ranked, rank,
};
use liteplayer_http::PublicHttp;
use liteplayer_library::RecordingMetadata;
use reqwest::{
    Url,
    header::{HeaderMap, HeaderValue},
};
use serde_json::Value;

const CANDIDATE_LIMIT: usize = 8;
const YOUTUBE: &str = "https://www.googleapis.com/youtube/v3/";
const SOUNDCLOUD: &str = "https://api.soundcloud.com/";

pub(super) fn credential(provider: Provider) -> Option<String> {
    let name = match provider {
        Provider::YouTube => "LITEPLAYER_YOUTUBE_API_KEY",
        Provider::SoundCloud => "LITEPLAYER_SOUNDCLOUD_ACCESS_TOKEN",
        _ => return None,
    };
    std::env::var(name).ok().filter(|value| {
        !value.is_empty() && value.len() <= 4096 && value.bytes().all(|b| b.is_ascii_graphic())
    })
}

pub(super) struct Catalog(pub Provider);

fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}

fn label(raw: &str) -> String {
    raw.chars().filter(|c| !c.is_control()).take(512).collect()
}

pub(super) fn identifier(provider: Provider, id: &str) -> bool {
    match provider {
        Provider::YouTube | Provider::YtDlp => {
            id.len() == 11
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        }
        Provider::SoundCloud => {
            let digits = id.strip_prefix("soundcloud:tracks:").unwrap_or(id);
            !digits.is_empty() && digits.len() <= 20 && digits.bytes().all(|b| b.is_ascii_digit())
        }
        _ => false,
    }
}

fn sc_permalink(raw: &str) -> Option<String> {
    let mut url = Url::parse(raw).ok()?;
    if url.scheme() != "https"
        || url.host_str() != Some("soundcloud.com")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
        || url
            .path_segments()?
            .filter(|segment| !segment.is_empty())
            .count()
            != 2
    {
        return None;
    }
    url.set_query(None);
    url.set_fragment(None);
    Some(url.into())
}

fn duration_ms(input: &str) -> Option<i64> {
    let mut time = input.strip_prefix("PT")?;
    let mut seconds = 0i64;
    for (unit, multiplier) in [('H', 3600), ('M', 60), ('S', 1)] {
        if let Some((number, rest)) = time.split_once(unit) {
            if number.is_empty() || !number.bytes().all(|c| c.is_ascii_digit()) {
                return None;
            }
            seconds = seconds.checked_add(number.parse::<i64>().ok()?.checked_mul(multiplier)?)?;
            time = rest;
        }
    }
    (seconds > 0 && time.is_empty())
        .then(|| seconds.checked_mul(1000))
        .flatten()
}

fn catalog_candidate(provider: Provider, value: &Value) -> Option<Candidate> {
    let id = match provider {
        Provider::YouTube => field(value, "id").to_owned(),
        Provider::SoundCloud => value["urn"].as_str().map(str::to_owned).or_else(|| {
            value["id"]
                .as_u64()
                .map(|id| format!("soundcloud:tracks:{id}"))
        })?,
        _ => return None,
    };
    if !identifier(provider, &id) {
        return None;
    }
    let (title, subtitle, artists, duration, isrc, access, link) = match provider {
        Provider::YouTube => {
            let snippet = &value["snippet"];
            let channel = label(field(snippet, "channelTitle"));
            (
                label(field(snippet, "title")),
                channel,
                Vec::new(),
                duration_ms(field(&value["contentDetails"], "duration")),
                None,
                Availability::External,
                format!("https://www.youtube.com/watch?v={id}"),
            )
        }
        Provider::SoundCloud => {
            if field(value, "sharing") == "private" {
                return None;
            }
            let publisher = &value["publisher_metadata"];
            let artists = [label(field(publisher, "artist"))]
                .into_iter()
                .filter(|name| !name.is_empty())
                .collect();
            let access = match field(value, "access") {
                "playable" => Availability::CatalogPlayable,
                "preview" => Availability::Preview,
                _ => Availability::Blocked,
            };
            (
                label(field(value, "title")),
                label(field(&value["user"], "username")),
                artists,
                value["duration"].as_i64().filter(|d| *d > 0),
                publisher["isrc"]
                    .as_str()
                    .filter(|code| {
                        code.len() == 12 && code.bytes().all(|b| b.is_ascii_alphanumeric())
                    })
                    .map(str::to_ascii_uppercase),
                access,
                sc_permalink(field(value, "permalink_url"))?,
            )
        }
        _ => return None,
    };
    if title.trim().is_empty() {
        return None;
    }
    Some(Candidate {
        id: CandidateId {
            provider,
            locator: id,
        },
        metadata: RecordingMetadata {
            title,
            artists,
            duration_ms: duration,
            isrc,
            ..Default::default()
        },
        subtitle,
        access,
        local_item: None,
        link: Some(link),
        confirmed: false,
        rating: Ranked::Unverified,
    })
}

// Allow familiar video title wrappers while keeping credits unverified.
pub(super) fn catalog_rank(track: &RecordingMetadata, candidate: &Candidate) -> Ranked {
    if !matches!(candidate.id.provider, Provider::YouTube | Provider::YtDlp) {
        return rank(track, &candidate.metadata);
    }
    let raw = &candidate.metadata.title;
    let title = [" - ", " – ", " — "]
        .into_iter()
        .find_map(|separator| {
            let (credit, title) = raw.split_once(separator)?;
            let supplied = liteplayer_library::normalize(credit);
            let expected = liteplayer_library::normalize(&track.artists.join(" "));
            (!expected.is_empty() && supplied == expected).then_some(title.trim())
        })
        .unwrap_or(raw);
    let title = title
        .strip_suffix(')')
        .and_then(|text| text.rsplit_once('('))
        .or_else(|| {
            title
                .strip_suffix(']')
                .and_then(|text| text.rsplit_once('['))
        })
        .filter(|(_, suffix)| {
            matches!(
                liteplayer_library::normalize(suffix).as_str(),
                "official video"
                    | "official music video"
                    | "official audio"
                    | "audio"
                    | "lyric video"
                    | "lyrics"
            )
        })
        .map_or(title, |(base, _)| base.trim_end());
    let mut metadata = candidate.metadata.clone();
    metadata.title = title.to_owned();
    rank(track, &metadata)
}

impl Catalog {
    fn run<T>(
        &self,
        context: &ProviderContext<'_>,
        operation: impl AsyncFnOnce(PublicHttp, HeaderMap) -> Result<T, String>,
    ) -> Result<T, String> {
        let permit = context.online(self.0)?;
        let token = credential(self.0).ok_or("API credentials have not been configured.")?;
        let (header, raw) = if self.0 == Provider::YouTube {
            ("x-goog-api-key", token)
        } else {
            ("authorization", format!("OAuth {token}"))
        };
        let mut secret = HeaderValue::from_str(&raw).map_err(|_| "Invalid API credentials.")?;
        secret.set_sensitive(true);
        let mut headers = HeaderMap::new();
        headers.insert(header, secret);
        headers.insert("accept", HeaderValue::from_static("application/json"));
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| "Could not start the provider worker.")?;
        let result = runtime.block_on(async {
            if !permit.allowed() {
                return Err("Network access was disabled.".into());
            }
            operation(PublicHttp::new().map_err(super::http_message)?, headers).await
        });
        // An OS DNS lookup already in progress may outlive a cancelled HTTP future.
        runtime.shutdown_background();
        result
    }
}

impl MusicProvider for Catalog {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String> {
        let Some(track) = context.recording() else {
            return Ok(Vec::new());
        };
        if track.title.trim().is_empty() {
            return Ok(Vec::new());
        }
        let query = format!("{} {}", track.artists.join(" "), track.title)
            .chars()
            .take(240)
            .collect::<String>();
        self.run(context, async |client, headers| {
            let mut url = Url::parse(if self.0 == Provider::YouTube {
                YOUTUBE
            } else {
                SOUNDCLOUD
            })
            .map_err(|_| "Invalid API URL.")?;
            let permit = context.online(self.0)?;
            if self.0 == Provider::YouTube {
                url.set_path("/youtube/v3/search");
                url.query_pairs_mut().extend_pairs([
                    ("part", "snippet"),
                    ("type", "video"),
                    ("maxResults", "8"),
                    ("q", query.as_str()),
                    ("fields", "items(id(videoId))"),
                ]);
                let search = get(&client, url, headers.clone(), permit, context).await?;
                let ids = search["items"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .take(CANDIDATE_LIMIT)
                    .filter_map(|item| item["id"]["videoId"].as_str())
                    .filter(|id| identifier(self.0, id))
                    .collect::<Vec<_>>();
                if ids.is_empty() {
                    return Ok(Vec::new());
                }
                url = youtube_videos(&ids.join(","));
            } else {
                url.set_path("/tracks");
                url.query_pairs_mut().extend_pairs([
                    ("q", query.as_str()),
                    ("limit", "8"),
                    ("linked_partitioning", "true"),
                ]);
            }
            let data = get(&client, url, headers, permit, context).await?;
            let list = match self.0 {
                Provider::YouTube => &data["items"],
                _ if data.is_array() => &data,
                _ => &data["collection"],
            };
            let mut candidates = list
                .as_array()
                .into_iter()
                .flatten()
                .take(CANDIDATE_LIMIT)
                .filter_map(|value| catalog_candidate(self.0, value))
                .collect::<Vec<_>>();
            if context.query.is_none() {
                for candidate in &mut candidates {
                    candidate.rating = catalog_rank(track, candidate);
                }
            }
            Ok(candidates)
        })
    }

    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String> {
        if self.0 != id.provider || !identifier(self.0, &id.locator) {
            return Err("Invalid catalog source.".into());
        }
        self.run(context, async |client, headers| {
            let url = if self.0 == Provider::YouTube {
                youtube_videos(&id.locator)
            } else {
                let mut url = Url::parse(SOUNDCLOUD).expect("valid constant");
                url.path_segments_mut()
                    .expect("HTTPS base URL")
                    .pop_if_empty()
                    .push("tracks")
                    .push(&id.locator);
                url
            };
            let data = get(&client, url, headers, context.online(self.0)?, context).await?;
            let record = if self.0 == Provider::YouTube {
                &data["items"][0]
            } else {
                &data
            };
            let candidate =
                catalog_candidate(self.0, record).ok_or("This source is no longer available.")?;
            if candidate.id != *id {
                return Err("The catalog returned a different source.".into());
            }
            Ok(candidate)
        })
    }

    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String> {
        context.online(self.0)?;
        let link = candidate
            .link
            .clone()
            .ok_or("This source has no browser link.")?;
        // YouTube is external-only. SoundCloud's full streams use HLS, which
        // cannot be passed to the restricted remote byte input as a single file.
        Ok(Playback::Browser(link))
    }
}

fn youtube_videos(ids: &str) -> Url {
    let mut url = Url::parse(YOUTUBE).expect("valid constant");
    url.set_path("/youtube/v3/videos");
    url.query_pairs_mut().extend_pairs([
        ("part", "snippet,contentDetails"),
        ("id", ids),
        (
            "fields",
            "items(id,snippet(title,channelTitle),contentDetails(duration))",
        ),
    ]);
    url
}

async fn get(
    client: &PublicHttp,
    url: Url,
    headers: HeaderMap,
    permit: &liteplayer_http::NetworkPermission,
    context: &ProviderContext<'_>,
) -> Result<Value, String> {
    let bytes = client
        .get(url, headers, permit, || context.cancel.cancelled())
        .await
        .map_err(super::http_message)?;
    serde_json::from_slice(&bytes).map_err(|_| "The provider returned invalid catalog data.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn youtube_uses_external_links_without_treating_channels_as_track_credits() {
        let video = json!({"id":"abcdefghijk","snippet":{"title":"Track (Live)","channelTitle":"Artist"},
            "contentDetails":{"duration":"PT1H2M3S"}});
        let candidate = catalog_candidate(Provider::YouTube, &video).unwrap();
        assert_eq!(candidate.metadata.duration_ms, Some(3_723_000));
        assert!(candidate.metadata.artists.is_empty());
        assert_eq!(candidate.access, Availability::External);
        assert_eq!(
            candidate.link.as_deref(),
            Some("https://www.youtube.com/watch?v=abcdefghijk")
        );
        let track = RecordingMetadata {
            title: "Track".into(),
            artists: vec!["Artist".into()],
            ..Default::default()
        };
        assert_eq!(catalog_rank(&track, &candidate), Ranked::Different);
        let mut candidate = candidate;
        candidate.metadata.title = "Artist - Track (Official Audio)".into();
        assert_eq!(catalog_rank(&track, &candidate), Ranked::Unverified);
        assert_eq!(duration_ms("PT2M3.5S"), None);
        assert_eq!(duration_ms("P1D"), None);
    }

    #[test]
    fn soundcloud_preserves_restrictions_and_validates_publishers_link() {
        for (access, expected) in [
            ("playable", Availability::CatalogPlayable),
            ("preview", Availability::Preview),
            ("blocked", Availability::Blocked),
            ("unexpected", Availability::Blocked),
        ] {
            let mut track = json!({"urn":"soundcloud:tracks:123","title":"Track","duration":124000,
                "access":access,"permalink_url":"https://soundcloud.com/artist/track",
                "user":{"username":"Uploader"}});
            let candidate = catalog_candidate(Provider::SoundCloud, &track).unwrap();
            assert_eq!(candidate.access, expected);
            assert_eq!(candidate.subtitle, "Uploader");
            track["permalink_url"] = json!("https://soundcloud.com.evil.invalid/artist/track");
            assert!(catalog_candidate(Provider::SoundCloud, &track).is_none());
        }
    }
}
