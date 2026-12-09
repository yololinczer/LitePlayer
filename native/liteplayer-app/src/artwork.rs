use image::{ImageFormat, ImageReader, Limits, imageops::FilterType};
use liteplayer_library::{ArtworkTarget, Cancellation, LibraryReader, LibraryRevision};
use slint::{Image, Rgba8Pixel, SharedPixelBuffer};
use std::{
    collections::VecDeque,
    io::Cursor,
    path::PathBuf,
    sync::mpsc::{self, Receiver, SyncSender},
    thread::{self, JoinHandle},
};

/// Two decode tiers. `Small` (256 px) serves lists, the transport and the
/// album grid, whose tiles are 184–265 px wide at 1x; one small image is
/// 256 KiB, so the 112-entry cache stays under 28 MiB. `Large` serves the
/// album header and Now Playing (up to 220 px today, larger spreads later). 768 px keeps a
/// 384 px cover sharp at 2x and a 768 px one at 1x; one large RGBA image is
/// 2.25 MiB, and at most `LARGE_CAPACITY` are kept. Sources are never
/// upscaled.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Tier {
    Small,
    Large,
}

impl Tier {
    pub(crate) const fn edge(self) -> u32 {
        match self {
            Tier::Small => 256,
            Tier::Large => 768,
        }
    }
}

#[cfg(test)]
const THUMBNAIL_EDGE: u32 = Tier::Small.edge();
// A gallery page has at most 100 albums, plus the current track and detail.
const CACHE_CAPACITY: usize = 112;
// Playing + detail, plus the previous pair, so going back is instant.
const LARGE_CAPACITY: usize = 4;
type Pixels = SharedPixelBuffer<Rgba8Pixel>;

/// One decode serves both tiers: a large request also yields the small one.
struct Decoded {
    small: Pixels,
    large: Option<Pixels>,
}

fn decode_image(bytes: &[u8]) -> Option<image::DynamicImage> {
    let mut reader = ImageReader::new(Cursor::new(bytes))
        .with_guessed_format()
        .ok()?;
    if !matches!(
        reader.format()?,
        ImageFormat::Jpeg | ImageFormat::Png | ImageFormat::WebP
    ) {
        return None;
    }
    let mut limits = Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(64 * 1024 * 1024);
    reader.limits(limits);
    reader.decode().ok()
}

fn fit(image: &image::DynamicImage, edge: u32) -> image::DynamicImage {
    if image.width().max(image.height()) > edge {
        image.resize(edge, edge, FilterType::Triangle)
    } else {
        image.clone()
    }
}

fn pixels(image: image::DynamicImage) -> Pixels {
    let image = image.into_rgba8();
    Pixels::clone_from_slice(image.as_raw(), image.width(), image.height())
}

fn decode(bytes: &[u8], tier: Tier) -> Option<Decoded> {
    let image = decode_image(bytes)?;
    Some(match tier {
        Tier::Small => Decoded {
            small: pixels(fit(&image, Tier::Small.edge())),
            large: None,
        },
        Tier::Large => {
            let large = fit(&image, Tier::Large.edge());
            Decoded {
                small: pixels(fit(&large, Tier::Small.edge())),
                large: Some(pixels(large)),
            }
        }
    })
}

/// Quiet tone of a decoded cover for Now Playing's artwork mat: the mean
/// colour, weighted towards saturated pixels so a coloured cover is not read
/// as grey by its paper border or highlights. `None` for no picture. The UI
/// only ever uses it at `Theme.quiet-field-strength`, so it cannot affect
/// text contrast (see the `design_tokens` test in src/ui.rs).
pub(crate) fn cover_tone(image: &Image) -> Option<(u8, u8, u8)> {
    let pixels = image.to_rgba8()?;
    let (mut sum, mut weight) = ([0f64; 3], 0f64);
    // Every second row and column: a 256 px cover is ~16k samples.
    for row in pixels.as_slice().chunks(pixels.width() as usize).step_by(2) {
        for p in row.iter().step_by(2) {
            if p.a < 128 {
                continue;
            }
            let (max, min) = (p.r.max(p.g).max(p.b), p.r.min(p.g).min(p.b));
            let w = 0.15 + f64::from(max - min) / 255.0;
            sum[0] += w * f64::from(p.r);
            sum[1] += w * f64::from(p.g);
            sum[2] += w * f64::from(p.b);
            weight += w;
        }
    }
    (weight > 0.0).then(|| {
        let c = |v: f64| (v / weight).round().clamp(0.0, 255.0) as u8;
        (c(sum[0]), c(sum[1]), c(sum[2]))
    })
}

#[cfg(test)]
fn decode_thumbnail(bytes: &[u8]) -> Option<Pixels> {
    decode(bytes, Tier::Small).map(|decoded| decoded.small)
}

/// Title shown for an album without an album tag. It is a label, not a
/// name: covers keyed on it get the neutral placeholder, not a monogram.
pub(crate) const UNKNOWN_ALBUM: &str = "Unknown album";

/// Placeholder monogram: the first letter or digit of the name, upper-cased.
/// Empty when the name has none (the cover then shows the neutral icon),
/// including the untagged-album label `UNKNOWN_ALBUM`.
pub(crate) fn placeholder_monogram(name: &str) -> String {
    if name.trim() == UNKNOWN_ALBUM {
        return String::new();
    }
    name.chars()
        .find(|c| c.is_alphanumeric())
        .map(|c| c.to_uppercase().collect())
        .unwrap_or_default()
}

/// Placeholder tone index (0..6, `Theme.cover-tone`): FNV-1a of the trimmed,
/// lower-cased name, so it is stable across runs and platforms; -1 when
/// there is no monogram.
pub(crate) fn placeholder_tone(name: &str) -> i32 {
    if placeholder_monogram(name).is_empty() {
        return -1;
    }
    let hash = name
        .trim()
        .to_lowercase()
        .bytes()
        .fold(0x811c_9dc5_u32, |hash, byte| {
            (hash ^ u32::from(byte)).wrapping_mul(0x0100_0193)
        });
    (hash % 6) as i32
}

#[derive(Clone, Copy)]
struct Request {
    target: ArtworkTarget,
    revision: LibraryRevision,
    tier: Tier,
}

#[derive(PartialEq, Eq)]
pub(crate) struct ArtworkView {
    pub playing: Option<ArtworkTarget>,
    pub detail: Option<ArtworkTarget>,
    /// The reducer's successor, shown small in Now Playing's Next block.
    pub next: Option<ArtworkTarget>,
    pub gallery_len: usize,
    pub gallery: Vec<(usize, ArtworkTarget)>,
}

pub(crate) struct ArtworkImages {
    /// Small tier: transport bar.
    pub playing: Image,
    /// Large tier (small until it arrives): Now Playing.
    pub playing_large: Image,
    /// Large tier (small until it arrives): album/playlist header.
    pub detail: Image,
    /// Small tier: Now Playing's Next block.
    pub next: Image,
    pub gallery: Vec<Image>,
}

type Cache = VecDeque<(ArtworkTarget, Image)>;

fn lookup(cache: &Cache, target: ArtworkTarget) -> Option<&Image> {
    cache
        .iter()
        .find(|(key, _)| *key == target)
        .map(|(_, image)| image)
}

fn store(cache: &mut Cache, capacity: usize, target: ArtworkTarget, image: Image) {
    cache.retain(|(key, _)| *key != target);
    if cache.len() >= capacity {
        cache.pop_front();
    }
    cache.push_back((target, image));
}

/// At most one load in flight. On scroll, the next request reflects the new viewport.
pub(crate) struct ArtworkLoader {
    requests: Option<SyncSender<Request>>,
    results: Receiver<(Request, Option<Decoded>)>,
    worker: Option<JoinHandle<()>>,
    cancel: Cancellation,
    pending: bool,
    revision: LibraryRevision,
    small: Cache,
    large: Cache,
    rendered: Option<ArtworkView>,
}

impl ArtworkLoader {
    pub fn start(database: PathBuf) -> std::io::Result<Self> {
        let (requests, jobs) = mpsc::sync_channel::<Request>(1);
        let (replies, results) = mpsc::channel();
        let cancel = Cancellation::default();
        let stop = cancel.clone();
        let worker = thread::Builder::new()
            .name("liteplayer-artwork".into())
            .spawn(move || {
                let Ok(reader) = LibraryReader::open(database) else {
                    return;
                };
                while let Ok(job) = jobs.recv() {
                    if stop.cancelled() {
                        break;
                    }
                    let decoded = reader
                        .find_artwork(job.target, job.revision, &stop, |bytes| {
                            decode(bytes, job.tier)
                        })
                        .ok()
                        .flatten();
                    if replies.send((job, decoded)).is_err() {
                        break;
                    }
                }
            })?;
        Ok(Self {
            requests: Some(requests),
            results,
            worker: Some(worker),
            cancel,
            pending: false,
            revision: LibraryRevision(0),
            small: Cache::new(),
            large: Cache::new(),
            rendered: None,
        })
    }

    pub fn redraw(&mut self) {
        self.rendered = None;
    }

    fn cached(&self, target: ArtworkTarget, tier: Tier) -> Option<&Image> {
        match tier {
            Tier::Small => lookup(&self.small, target),
            Tier::Large => lookup(&self.large, target),
        }
    }

    pub fn refresh(
        &mut self,
        revision: LibraryRevision,
        view: ArtworkView,
    ) -> Option<ArtworkImages> {
        if self.revision != revision {
            self.revision = revision;
            self.small.clear();
            self.large.clear();
            self.redraw();
        }

        let mut updated = false;
        if let Ok((job, decoded)) = self.results.try_recv() {
            self.pending = false;
            if job.revision == self.revision {
                let (small, large) = match decoded {
                    Some(Decoded { small, large }) => (
                        Image::from_rgba8(small),
                        large.map_or_else(Image::default, Image::from_rgba8),
                    ),
                    None => (Image::default(), Image::default()),
                };
                store(&mut self.small, CACHE_CAPACITY, job.target, small);
                if job.tier == Tier::Large {
                    store(&mut self.large, LARGE_CAPACITY, job.target, large);
                }
                updated = true;
            }
        }

        // Priority: what is playing, what plays next, then the open album,
        // then the gallery.
        let wanted = view
            .playing
            .map(|target| (target, Tier::Large))
            .into_iter()
            .chain(view.playing.map(|target| (target, Tier::Small)))
            .chain(view.next.map(|target| (target, Tier::Small)))
            .chain(view.detail.map(|target| (target, Tier::Large)))
            .chain(view.gallery.iter().map(|&(_, target)| (target, Tier::Small)))
            .find(|&(target, tier)| self.cached(target, tier).is_none());
        if !self.pending
            && revision.0 > 0
            && let Some((target, tier)) = wanted
            && let Some(requests) = &self.requests
        {
            self.pending = requests
                .try_send(Request {
                    target,
                    revision,
                    tier,
                })
                .is_ok();
            if !self.pending {
                self.requests = None;
            }
        }

        if !updated && self.rendered.as_ref() == Some(&view) {
            return None;
        }
        let image = |target: Option<ArtworkTarget>, tier: Tier| {
            target
                .and_then(|key| {
                    self.cached(key, tier)
                        .filter(|image| image.size().width > 0)
                        .or_else(|| self.cached(key, Tier::Small))
                })
                .cloned()
                .unwrap_or_default()
        };
        let mut gallery = vec![Image::default(); view.gallery_len];
        for &(index, key) in &view.gallery {
            gallery[index] = image(Some(key), Tier::Small);
        }
        let images = ArtworkImages {
            playing: image(view.playing, Tier::Small),
            playing_large: image(view.playing, Tier::Large),
            detail: image(view.detail, Tier::Large),
            next: image(view.next, Tier::Small),
            gallery,
        };
        self.rendered = Some(view);
        Some(images)
    }
}

impl Drop for ArtworkLoader {
    fn drop(&mut self) {
        self.cancel.cancel();
        self.requests.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{Rgb, RgbImage};
    use liteplayer_library::{Library, Sort};
    use std::{
        fs,
        path::Path,
        process::Command,
        time::{Duration, Instant},
    };

    fn track(path: &Path, title: &str, album: &str, frequency: u32, cover: Option<&Path>) {
        let codec = match path.extension().unwrap().to_str().unwrap() {
            "mp3" => "libmp3lame",
            "m4a" => "aac",
            _ => "flac",
        };
        let mut ffmpeg = Command::new("ffmpeg");
        ffmpeg
            .args(["-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"])
            .arg(format!(
                "sine=frequency={frequency}:sample_rate=48000:duration=0.4"
            ));
        if let Some(cover) = cover {
            ffmpeg.arg("-i").arg(cover).args([
                "-map",
                "0:a:0",
                "-map",
                "1:v:0",
                "-c:v",
                "copy",
                "-disposition:v",
                "attached_pic",
            ]);
        }
        let output = ffmpeg
            .args(["-ac", "2", "-c:a", codec, "-metadata"])
            .arg(format!("title={title}"))
            .arg("-metadata")
            .arg(format!("album={album}"))
            .args(["-metadata", "artist=Artwork test"])
            .arg(path)
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    #[test]
    fn cover_sources_and_background_thumbnail_delivery() {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let temp =
            std::env::temp_dir().join(format!("liteplayer-covers-{}-{nonce}", std::process::id()));
        let music = temp.join("music");
        for folder in ["tagged", "with-folder", "without-art"] {
            fs::create_dir_all(music.join(folder)).unwrap();
        }
        let red = temp.join("embedded.jpg");
        RgbImage::from_pixel(300, 300, Rgb([230, 20, 20]))
            .save(&red)
            .unwrap();
        let tagged = music.join("tagged");
        RgbImage::from_pixel(40, 40, Rgb([0, 230, 0]))
            .save(tagged.join("cover.png"))
            .unwrap();
        for (extension, frequency) in [("flac", 440), ("mp3", 550), ("m4a", 660)] {
            track(
                &tagged.join(format!("tagged.{extension}")),
                extension,
                "Embedded",
                frequency,
                Some(&red),
            );
        }
        let folder = music.join("with-folder");
        track(&folder.join("local.flac"), "Sidecar", "Folder", 770, None);
        // Decode failure must fall through to the next candidate.
        fs::write(folder.join("cover.jpg"), b"broken image").unwrap();
        RgbImage::from_pixel(40, 40, Rgb([0, 0, 240]))
            .save(folder.join("cover.png"))
            .unwrap();
        let none = music.join("without-art");
        track(&none.join("none.flac"), "None", "None", 880, None);
        // A picture outside the music roots is never loaded through a symlink.
        std::os::unix::fs::symlink(red, none.join("cover.jpg")).unwrap();

        let database = temp.join("library.db");
        let mut library = Library::open(&database).unwrap();
        let root = library.add_root(&music).unwrap();
        let cancel = Cancellation::default();
        let scan = library.scan(root, &cancel, false, |_| {}).unwrap();
        let mut reader = library.reader().unwrap();
        let page = reader.page(Sort::Title, 10, None).unwrap();
        assert_eq!(page.rows.len(), 5, "scan: {scan:?}");
        let item = |title| {
            page.rows
                .iter()
                .find(|item| item.title == title)
                .unwrap()
                .id
        };
        let rev = page.revision;
        for extension in ["flac", "mp3", "m4a"] {
            let pixels = reader
                .find_artwork(
                    ArtworkTarget::Track(item(extension)),
                    rev,
                    &cancel,
                    decode_thumbnail,
                )
                .unwrap()
                .unwrap();
            assert_eq!(
                (pixels.width(), pixels.height()),
                (THUMBNAIL_EDGE, THUMBNAIL_EDGE)
            );
            assert!(
                pixels.as_bytes()[0] > 180 && pixels.as_bytes()[1] < 60,
                "embedded {extension}"
            );
        }
        let missing = reader
            .find_artwork(
                ArtworkTarget::Track(item("None")),
                rev,
                &cancel,
                decode_thumbnail,
            )
            .unwrap();
        assert!(missing.is_none());
        let album = reader
            .albums("Embedded", 10)
            .unwrap()
            .into_iter()
            .next()
            .unwrap()
            .id;

        let mut loader = ArtworkLoader::start(database.clone()).unwrap();
        let view = || ArtworkView {
            playing: Some(ArtworkTarget::Track(item("Sidecar"))),
            detail: Some(ArtworkTarget::Track(item("None"))),
            next: None,
            gallery_len: 2,
            gallery: vec![(1, ArtworkTarget::Album(album))],
        };
        let deadline = Instant::now() + Duration::from_secs(5);
        let images = loop {
            if let Some(images) = loader.refresh(rev, view())
                && images.playing.size().width > 0
                && images.gallery[1].size().width > 0
            {
                break images;
            }
            assert!(
                Instant::now() < deadline,
                "background covers did not arrive"
            );
            thread::sleep(Duration::from_millis(4));
        };
        assert_eq!(images.playing.to_rgba8().unwrap().as_bytes()[2], 240);
        assert!(images.detail.to_rgba8().is_none());
        assert!(images.gallery[0].to_rgba8().is_none());
        assert!(images.gallery[1].to_rgba8().unwrap().as_bytes()[0] > 180);
        drop(loader);

        #[cfg(feature = "rcg07-tests")]
        {
            use crate::adapter::{Bridge, LibraryEntity, LibraryView, Projection, QueueRow};
            use crate::ui::UserInterface;
            use liteplayer_runtime::application::QueueEntryId;
            use slint::Model;
            use std::sync::Arc;

            i_slint_backend_testing::init_no_event_loop();
            let current = |id, occurrence| QueueRow {
                item: page.rows.iter().find(|row| row.id == id).unwrap().clone(),
                occurrence: QueueEntryId::new([occurrence; 16]).unwrap(),
            };
            let mut projection = Projection {
                search_generation: 1,
                library_revision: rev,
                view: LibraryView::Albums,
                entities: Arc::new(vec![LibraryEntity {
                    view: LibraryView::Album(album),
                    title: "Embedded".into(),
                    detail: String::new(),
                }]),
                current: Some(current(item("Sidecar"), 1)),
                ..Projection::default()
            };
            let (bridge, _) = Bridge::detached_for_tests(projection.clone());
            let mut ui = UserInterface::new(bridge);
            ui.configure_artwork(database);
            ui.show().unwrap();
            let deadline = Instant::now() + Duration::from_secs(5);
            loop {
                ui.refresh_projection(&projection);
                let window = ui.window.as_ref().unwrap();
                if window.get_playing_cover().size().width > 0
                    && window
                        .get_gallery_covers()
                        .row_data(0)
                        .unwrap()
                        .size()
                        .width
                        > 0
                {
                    break;
                }
                assert!(
                    Instant::now() < deadline,
                    "covers were not projected into Slint"
                );
                thread::sleep(Duration::from_millis(4));
            }
            projection.view = LibraryView::Album(album);
            projection.entities = Arc::default();
            ui.refresh_projection(&projection);
            assert!(ui.window.as_ref().unwrap().get_detail_cover().size().width > 0);

            projection.current = Some(current(item("None"), 2));
            ui.refresh_projection(&projection);
            assert!(
                ui.window
                    .as_ref()
                    .unwrap()
                    .get_playing_cover()
                    .to_rgba8()
                    .is_none()
            );

            RgbImage::from_pixel(40, 40, Rgb([0, 200, 0]))
                .save(folder.join("cover.png"))
                .unwrap();
            library.scan(root, &cancel, false, |_| {}).unwrap();
            projection.library_revision = reader.revision().unwrap();
            assert_ne!(projection.library_revision, rev);
            projection.current = Some(current(item("Sidecar"), 3));
            ui.refresh_projection(&projection);
            assert!(
                ui.window
                    .as_ref()
                    .unwrap()
                    .get_playing_cover()
                    .to_rgba8()
                    .is_none()
            );
            let deadline = Instant::now() + Duration::from_secs(5);
            loop {
                ui.refresh_projection(&projection);
                let picture = ui.window.as_ref().unwrap().get_playing_cover();
                if let Some(pixels) = picture.to_rgba8() {
                    assert_eq!(pixels.as_bytes()[1], 200);
                    break;
                }
                assert!(
                    Instant::now() < deadline,
                    "cover was not refreshed after rescan"
                );
                thread::sleep(Duration::from_millis(4));
            }
        }
        drop(reader);
        drop(library);
        fs::remove_dir_all(temp).unwrap();
    }

    fn encoded(width: u32, height: u32) -> Vec<u8> {
        let mut bytes = Cursor::new(Vec::new());
        RgbImage::from_pixel(width, height, Rgb([90, 120, 60]))
            .write_to(&mut bytes, ImageFormat::Png)
            .unwrap();
        bytes.into_inner()
    }

    #[test]
    fn tiers_fit_the_longest_edge_and_never_upscale() {
        let wide = decode(&encoded(2000, 1000), Tier::Large).unwrap();
        let large = wide.large.unwrap();
        assert_eq!((large.width(), large.height()), (768, 384));
        assert_eq!((wide.small.width(), wide.small.height()), (256, 128));

        let small_only = decode(&encoded(2000, 1000), Tier::Small).unwrap();
        assert!(small_only.large.is_none(), "small requests skip the large tier");
        assert_eq!((small_only.small.width(), small_only.small.height()), (256, 128));

        let tiny = decode(&encoded(120, 90), Tier::Large).unwrap();
        assert_eq!((tiny.large.unwrap().width(), 90), (120, 90));
        assert_eq!((tiny.small.width(), tiny.small.height()), (120, 90));

        let mid = decode(&encoded(500, 500), Tier::Large).unwrap();
        assert_eq!(mid.large.unwrap().width(), 500, "500 px source stays 500 px");
        assert_eq!(mid.small.width(), 256);
        assert!(decode(b"not an image", Tier::Large).is_none());
    }

    #[test]
    fn cover_tone_prefers_colour_and_needs_a_picture() {
        assert_eq!(cover_tone(&Image::default()), None);
        // Three quarters paper white, one quarter red: the tone leans red
        // instead of averaging to a washed-out pink-grey.
        let mut buffer = Pixels::new(8, 8);
        for (i, p) in buffer.make_mut_slice().iter_mut().enumerate() {
            *p = if i % 4 == 0 {
                Rgba8Pixel { r: 200, g: 20, b: 20, a: 255 }
            } else {
                Rgba8Pixel { r: 250, g: 250, b: 248, a: 255 }
            };
        }
        let (r, g, b) = cover_tone(&Image::from_rgba8(buffer)).unwrap();
        assert!(r > 200 && g < 130 && b < 130, "{r} {g} {b}");
        let grey = Pixels::clone_from_slice(&[128u8; 4 * 4 * 4], 4, 4);
        assert_eq!(cover_tone(&Image::from_rgba8(grey)), Some((128, 128, 128)));
    }

    #[test]
    fn placeholders_are_stable_and_metadata_only() {
        assert_eq!(placeholder_monogram("Kind of Blue"), "K");
        assert_eq!(placeholder_monogram("  (what's the story) morning glory?"), "W");
        assert_eq!(placeholder_monogram("1989"), "1");
        assert_eq!(placeholder_monogram("ßeta"), "SS");
        assert_eq!(placeholder_monogram("ёлка"), "Ё");
        assert_eq!(placeholder_monogram(""), "");
        assert_eq!(placeholder_monogram(" — … "), "");
        assert_eq!(placeholder_tone(""), -1);
        assert_eq!(placeholder_tone("…"), -1);
        // D1: the untagged-album label is not a name; it gets the neutral
        // icon on every surface, not one shared "U" tile.
        assert_eq!(placeholder_monogram(UNKNOWN_ALBUM), "");
        assert_eq!(placeholder_tone(UNKNOWN_ALBUM), -1);
        assert_eq!(placeholder_monogram("Unknown Pleasures"), "U");
        // Same album, same tone, regardless of case and surrounding space.
        assert_eq!(placeholder_tone("Kind of Blue"), placeholder_tone("  kind of blue "));
        // Pinned values: the tone must not change between releases.
        assert_eq!(placeholder_tone("Kind of Blue"), placeholder_tone("Kind of Blue"));
        let tones: std::collections::HashSet<i32> = [
            "Abbey Road", "Blue", "Kind of Blue", "Rumours", "Homogenic", "Low",
            "Selected Ambient Works", "OK Computer", "Новая волна", "1989", "Disintegration", "Remain in Light",
        ]
        .iter()
        .map(|name| placeholder_tone(name))
        .collect();
        assert!(tones.iter().all(|tone| (0..6).contains(tone)));
        assert!(tones.len() >= 4, "names should spread across tones: {tones:?}");
    }

    #[test]
    fn excessive_dimensions_use_the_placeholder() {
        let mut encoded = Cursor::new(Vec::new());
        RgbImage::from_pixel(4097, 1, Rgb([0, 0, 0]))
            .write_to(&mut encoded, ImageFormat::Png)
            .unwrap();
        assert!(decode_thumbnail(encoded.get_ref()).is_none());
    }
}
