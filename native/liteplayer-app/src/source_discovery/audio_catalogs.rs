use super::{
    Availability, Candidate, CandidateId, MusicProvider, Playback, Provider, ProviderContext,
    Ranked, catalog_json, http_message, rank, remote_playback,
};
use crate::providers::{DirectHttps, SourceProvider};
use liteplayer_http::probe_audio;
use liteplayer_library::RecordingMetadata;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::sync::Arc;
use url::Url;

const ARCHIVE: &str = "https://archive.org/";
const RESULTS: usize = 8;
const ARCHIVE_ITEMS: usize = 4;

pub(super) struct AudioCatalog(pub Provider);

pub(super) struct CatalogFile {
    pub candidate: Candidate,
    pub url: String,
    // Some means the catalog grants file download. Archive includes the license URL.
    pub download: Option<String>,
}

fn text(value: &Value, key: &str) -> String {
    value[key]
        .as_str()
        .unwrap_or_default()
        .chars()
        .filter(|c| !c.is_control())
        .take(300)
        .collect()
}

fn id_is_valid(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id != "."
        && id != ".."
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.'))
}

fn supported_file(name: &str) -> bool {
    name.rsplit_once('.').is_some_and(|(_, extension)| {
        ["mp3", "flac", "m4a", "mp4"]
            .iter()
            .any(|ext| extension.eq_ignore_ascii_case(ext))
    })
}

fn archive_url(segments: &[&str]) -> Url {
    let mut url = Url::parse(ARCHIVE).expect("valid Archive URL");
    url.path_segments_mut()
        .expect("HTTPS URL")
        .pop_if_empty()
        .extend(segments);
    url
}

fn open_license(value: &str) -> bool {
    let Ok(url) = Url::parse(value) else {
        return false;
    };
    matches!(url.scheme(), "http" | "https")
        && matches!(
            url.host_str(),
            Some("creativecommons.org" | "www.creativecommons.org")
        )
        && url.username().is_empty()
        && url.password().is_none()
        && (url.path().starts_with("/licenses/") || url.path().starts_with("/publicdomain/"))
}

fn archive_download_license(value: &str) -> Option<String> {
    let url = Url::parse(value).ok()?;
    if !open_license(value) || url.query().is_some() || url.fragment().is_some() {
        return None;
    }
    let mut parts = url.path().trim_matches('/').split('/');
    let allowed = match (parts.next(), parts.next(), parts.next()) {
        (Some("licenses"), Some(kind), Some(version)) => {
            matches!(
                kind,
                "by" | "by-sa" | "by-nd" | "by-nc" | "by-nc-sa" | "by-nc-nd"
            ) && matches!(version, "1.0" | "2.0" | "2.5" | "3.0" | "4.0")
        }
        (Some("publicdomain"), Some("zero" | "mark"), Some("1.0")) => true,
        _ => false,
    };
    allowed.then(|| url.to_string())
}

fn archive_files(id: &str, item: &Value) -> Vec<CatalogFile> {
    let metadata = &item["metadata"];
    let license = text(metadata, "licenseurl");
    if !id_is_valid(id)
        || metadata["identifier"].as_str() != Some(id)
        || metadata["mediatype"].as_str() != Some("audio")
        || !open_license(&license)
        || [metadata, item].iter().any(|value| {
            value.get("access-restricted-item").is_some_and(|flag| {
                !matches!(flag.as_str(), Some("false" | "0")) && flag.as_bool() != Some(false)
            })
        })
    {
        return Vec::new();
    }
    let download = archive_download_license(&license);
    item["files"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|file| {
            let name = file["name"].as_str()?;
            if name.len() > 500
                || name.contains(['/', '\\'])
                || name.chars().any(char::is_control)
                || !supported_file(name)
                || file.get("private").is_some_and(|flag| {
                    !matches!(flag.as_str(), Some("false" | "0")) && flag.as_bool() != Some(false)
                })
            {
                return None;
            }
            let mut title = text(file, "title");
            if title.trim().is_empty() {
                title = name.rsplit_once('.')?.0.to_owned();
            }
            let mut artist = text(file, "artist");
            if artist.is_empty() {
                artist = text(metadata, "creator");
            }
            let duration_ms = file["length"].as_str().and_then(seconds_ms);
            let candidate = Candidate {
                id: CandidateId {
                    provider: Provider::Archive,
                    locator: format!("{id}/{name}"),
                },
                metadata: RecordingMetadata {
                    title,
                    artists: if artist.is_empty() {
                        vec![]
                    } else {
                        vec![artist.clone()]
                    },
                    album: text(metadata, "title"),
                    duration_ms,
                    ..Default::default()
                },
                subtitle: if artist.is_empty() {
                    "Open license".into()
                } else {
                    format!("{artist} · Open license")
                },
                access: Availability::NeedsCheck,
                local_item: None,
                link: Some(archive_url(&["details", id]).into()),
                confirmed: false,
                rating: Ranked::Unverified,
            };
            Some(CatalogFile {
                candidate,
                url: archive_url(&["download", id, name]).into(),
                download: download.clone(),
            })
        })
        .collect()
}

fn seconds_ms(value: &str) -> Option<i64> {
    let seconds: f64 = value.split(':').try_fold(0.0, |total, part| {
        let part = part.parse::<f64>().ok()?;
        (part >= 0.0 && part.is_finite()).then_some(total * 60.0 + part)
    })?;
    (seconds > 0.0 && seconds < 100_000.0).then_some((seconds * 1000.0).round() as i64)
}

fn owned_files<'a>(value: &'a Value, catalog: &str) -> impl Iterator<Item = CatalogFile> + 'a {
    let namespace: String = Sha256::digest(catalog.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    value["tracks"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(move |track| {
            let id = track["id"].as_str()?;
            let url = Url::parse(track["audio_url"].as_str()?).ok()?;
            let title = text(track, "title");
            if !id_is_valid(id)
                || title.trim().is_empty()
                || track["playback_allowed"].as_bool() != Some(true)
                || url.scheme() != "https"
                || !url.username().is_empty()
                || url.password().is_some()
                || url.as_str().len() > 2048
                || url.fragment().is_some()
                || url.query().is_some()
            {
                return None;
            }
            let artists: Vec<_> = track["artists"]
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
            let candidate = Candidate {
                id: CandidateId {
                    provider: Provider::OwnServer,
                    locator: format!("{namespace}/{id}"),
                },
                subtitle: artists.join(", "),
                metadata: RecordingMetadata {
                    title,
                    artists,
                    album: text(track, "album"),
                    year: text(track, "year"),
                    duration_ms: track["duration_ms"].as_i64().filter(|n| *n > 0),
                    isrc: liteplayer_library::normalize_isrc(&text(track, "isrc")),
                },
                access: Availability::NeedsCheck,
                local_item: None,
                link: None,
                confirmed: false,
                rating: Ranked::Unverified,
            };
            Some(CatalogFile {
                candidate,
                url: url.into(),
                download: (track["download_allowed"].as_bool() == Some(true))
                    .then(|| "Download permitted by the catalog owner".to_owned()),
            })
        })
}

impl AudioCatalog {
    fn own_data(&self, context: &ProviderContext<'_>) -> Result<Arc<Value>, String> {
        context.online(self.0)?;
        let url = context
            .grants
            .server
            .as_deref()
            .and_then(|value| Url::parse(value).ok())
            .ok_or("Set the HTTPS catalog URL in Audio sources.")?;
        let fetch = || catalog_json(self.0, url, context).map(Arc::new);
        match &context.grants.own_catalog {
            Some(snapshot) => snapshot.get_or_init(fetch).clone(),
            None => fetch(),
        }
    }

    pub(super) fn files(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<CatalogFile, String> {
        if id.provider != self.0 {
            return Err("Invalid catalog source.".into());
        }
        let found = if self.0 == Provider::Archive {
            let (item, _) = id
                .locator
                .split_once('/')
                .filter(|(item, _)| id_is_valid(item))
                .ok_or("Invalid Archive source.")?;
            let data = catalog_json(self.0, archive_url(&["metadata", item]), context)?;
            archive_files(item, &data)
                .into_iter()
                .find(|file| file.candidate.id == *id)
        } else {
            let data = self.own_data(context)?;
            owned_files(&data, context.grants.server.as_deref().unwrap_or_default())
                .find(|file| file.candidate.id == *id)
        };
        found.ok_or_else(|| "The catalog no longer lists this recording for playback.".into())
    }

    fn check(
        &self,
        candidate: &mut Candidate,
        url: &str,
        context: &ProviderContext<'_>,
    ) -> Result<crate::providers::OnlineSource, String> {
        let provider = DirectHttps(context.online(self.0)?.clone());
        let source = provider
            .resolve(&url.to_owned(), context.cancel)
            .map_err(|_| "This catalog returned an invalid audio URL.")?;
        let cancel = context.cancel.clone();
        let duration =
            probe_audio(&source.request, move || cancel.cancelled()).map_err(http_message)?;
        candidate.metadata.duration_ms = duration.or(candidate.metadata.duration_ms);
        candidate.access = Availability::Embedded;
        Ok(source)
    }
}

impl MusicProvider for AudioCatalog {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String> {
        let Some(recording) = context.recording() else {
            return Ok(vec![]);
        };
        let query = format!("{} {}", recording.artists.join(" "), recording.title)
            .chars()
            .map(|c| if c.is_alphanumeric() { c } else { ' ' })
            .take(200)
            .collect::<String>();
        let query = query.split_whitespace().collect::<Vec<_>>().join(" ");
        if query.is_empty() {
            return Ok(vec![]);
        }
        let mut hits: Vec<_> = if self.0 == Provider::OwnServer {
            let data = self.own_data(context)?;
            let terms = query
                .split_whitespace()
                .map(str::to_lowercase)
                .collect::<Vec<_>>();
            owned_files(&data, context.grants.server.as_deref().unwrap_or_default())
                .filter(|file| {
                    let candidate = &file.candidate;
                    let fields = format!(
                        "{} {}",
                        candidate.metadata.title,
                        candidate.metadata.artists.join(" ")
                    )
                    .to_lowercase();
                    terms.iter().all(|term| fields.contains(term))
                })
                .map(|file| file.candidate)
                .collect()
        } else {
            let mut url = archive_url(&["advancedsearch.php"]);
            let query =
                format!("mediatype:audio AND ({query}) AND licenseurl:*creativecommons.org*");
            url.query_pairs_mut()
                .append_pair("q", &query)
                .append_pair("fl[]", "identifier")
                .append_pair("rows", "4")
                .append_pair("output", "json");
            let data = catalog_json(self.0, url, context)?;
            let mut hits = Vec::new();
            for doc in data["response"]["docs"]
                .as_array()
                .into_iter()
                .flatten()
                .take(ARCHIVE_ITEMS)
            {
                let Some(id) = doc["identifier"].as_str().filter(|id| id_is_valid(id)) else {
                    continue;
                };
                match catalog_json(self.0, archive_url(&["metadata", id]), context) {
                    Ok(item) => hits.extend(
                        archive_files(id, &item)
                            .into_iter()
                            .map(|file| file.candidate),
                    ),
                    Err(_) if !hits.is_empty() => break,
                    Err(message) => return Err(message),
                }
            }
            hits
        };
        if context.query.is_none() {
            hits.retain_mut(|candidate| {
                candidate.rating = rank(recording, &candidate.metadata);
                candidate.rating != Ranked::Different
                    || liteplayer_library::normalize(&candidate.metadata.title)
                        .contains(&liteplayer_library::normalize(&recording.title))
            });
        }
        hits.sort_by_key(|candidate| std::cmp::Reverse(candidate.rating.priority()));
        hits.truncate(RESULTS);
        Ok(hits)
    }

    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String> {
        let CatalogFile {
            mut candidate, url, ..
        } = self.files(id, context)?;
        self.check(&mut candidate, &url, context)?;
        Ok(candidate)
    }

    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String> {
        let CatalogFile {
            candidate: mut checked,
            url,
            ..
        } = self.files(&candidate.id, context)?;
        let mut source = self.check(&mut checked, &url, context)?;
        source.request = source
            .request
            .with_slot(context.grants.slots[self.0 as usize].clone());
        Ok(remote_playback(source, checked.metadata))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn archive_accepts_only_open_public_audio_and_builds_encoded_urls() {
        let mut item = json!({"metadata":{"identifier":"music","mediatype":"audio",
            "licenseurl":"http://creativecommons.org/licenses/by/4.0/"},
            "files":[{"name":"Track #1.mp3", "title":"Track", "length":"3:15.5"},
                {"name":"private.flac", "private":"true"}, {"name":"../b.mp3"},
                {"name":"stream.m3u8"}]});
        let data = archive_files("music", &item);
        assert_eq!(data.len(), 1);
        assert_eq!(data[0].candidate.metadata.duration_ms, Some(195_500));
        assert_eq!(
            data[0].url,
            "https://archive.org/download/music/Track%20%231.mp3"
        );
        assert!(!data[0].candidate.playable());
        assert!(data[0].download.is_some());
        assert!(archive_download_license("https://creativecommons.org/licenses/").is_none());
        item["metadata"]["licenseurl"] =
            json!("https://creativecommons.org.example.com/licenses/by/4.0/");
        assert!(archive_files("music", &item).is_empty());
    }

    #[test]
    fn owned_catalog_requires_an_explicit_playback_grant_and_stable_https() {
        let mut track = json!({"id":"1","title":"Song","artists":["A"],"audio_url":"https://example.org/a.flac","playback_allowed":true});
        assert_eq!(
            owned_files(
                &json!({"tracks":[track]}),
                "https://example.com/catalog.json"
            )
            .count(),
            1
        );
        assert!(
            owned_files(
                &json!({"tracks":[track]}),
                "https://example.com/catalog.json"
            )
            .next()
            .unwrap()
            .download
            .is_none()
        );
        track["download_allowed"] = json!(true);
        assert!(
            owned_files(
                &json!({"tracks":[track]}),
                "https://example.com/catalog.json"
            )
            .next()
            .unwrap()
            .download
            .is_some()
        );
        track["playback_allowed"] = json!(false);
        assert_eq!(
            owned_files(
                &json!({"tracks":[track]}),
                "https://example.com/catalog.json"
            )
            .count(),
            0
        );
        track["playback_allowed"] = json!(true);
        track["audio_url"] = json!("https://user:pass@example.org/a.flac");
        assert_eq!(
            owned_files(
                &json!({"tracks":[track]}),
                "https://example.com/catalog.json"
            )
            .count(),
            0
        );
    }
}
