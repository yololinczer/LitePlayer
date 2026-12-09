//! Sole private native boundary. No pointer or borrowed native object escapes.
use crate::{
    FfmpegError, LibraryVersion, LinkedVersions, MediaInfo, NativeError, Operation, PacketInfo,
    StreamIndex, StreamInfo, StreamKind, TimeBase,
};
use ffmpeg_sys_next as sys;
use std::{ffi::CStr, marker::PhantomData, ptr::NonNull, rc::Rc, time::Duration};

const MAX_STREAMS: usize = 256;

mod avio;
mod decoder;
mod frame;
mod resample;
pub(crate) use decoder::DecoderOwner;
pub(crate) use frame::FrameOwner;
pub(crate) use resample::ResamplerOwner;

#[cfg(test)]
static INPUT_TEST_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

#[cfg(test)]
mod counts {
    use std::cell::Cell;
    std::thread_local! { static COUNTS: Cell<[u64; 6]> = const { Cell::new([0; 6]) }; }
    fn increment(index: usize) {
        COUNTS.with(|c| {
            let mut value = c.get();
            value[index] += 1;
            c.set(value);
        });
    }
    pub(super) fn codec_alloc() {
        increment(0);
    }
    pub(super) fn codec_free() {
        increment(1);
    }
    pub(super) fn frame_alloc() {
        increment(2);
    }
    pub(super) fn frame_free() {
        increment(3);
    }
    pub(super) fn resampler_alloc() {
        increment(4);
    }
    pub(super) fn resampler_free() {
        increment(5);
    }
    pub(super) fn snapshot() -> [u64; 6] {
        COUNTS.with(Cell::get)
    }
}

struct Options {
    raw: *mut sys::AVDictionary,
}

impl Options {
    fn local() -> Result<Self, FfmpegError> {
        let mut options = Self {
            raw: std::ptr::null_mut(),
        };
        for (key, value) in [(c"protocol_whitelist", c"file"), (c"max_streams", c"256")] {
            // SAFETY: raw is null or an exclusively owned dictionary; the static
            // NUL-terminated strings are copied by av_dict_set with flags=0.
            let ret =
                unsafe { sys::av_dict_set(&mut options.raw, key.as_ptr(), value.as_ptr(), 0) };
            if ret < 0 {
                return Err(native_error(Operation::ConfigureInput, ret));
            }
        }
        Ok(options)
    }
}

impl Drop for Options {
    fn drop(&mut self) {
        // SAFETY: this is the sole owner of the dictionary remaining after open;
        // av_dict_free accepts null and sets its argument to null.
        unsafe { sys::av_dict_free(&mut self.raw) };
    }
}

pub(super) struct InputOwner {
    raw: NonNull<sys::AVFormatContext>,
    source: Rc<()>,
    avio: Option<avio::CustomAvio>,
    _confined: PhantomData<Rc<()>>,
}

#[derive(Clone, Copy)]
enum InputPolicy {
    Local,
    Audio,
    AudioHeaders,
}

impl InputOwner {
    #[cfg(feature = "diagnostics")]
    fn open_container(name: &CStr) -> Result<Self, FfmpegError> {
        let mut options = Options::local()?;
        let mut raw = std::ptr::null_mut();
        // SAFETY: raw begins null so FFmpeg allocates the context; name is valid
        // for this call and FFmpeg copies it. options has a unique owner. On
        // failure avformat_open_input frees its context and nulls raw.
        let ret = unsafe {
            sys::avformat_open_input(&mut raw, name.as_ptr(), std::ptr::null(), &mut options.raw)
        };
        if ret < 0 {
            return Err(native_error(Operation::OpenInput, ret));
        }
        let raw = NonNull::new(raw).ok_or(FfmpegError::InvalidMetadata)?;
        Ok(Self {
            raw,
            source: Rc::new(()),
            avio: None,
            _confined: PhantomData,
        })
    }

    #[cfg(feature = "diagnostics")]
    pub(super) fn open(name: &CStr) -> Result<Self, FfmpegError> {
        let owner = Self::open_container(name)?;
        // SAFETY: owner uniquely owns a successfully opened, live context; no
        // borrowed stream/packet data exists while discovery mutates it.
        let ret =
            unsafe { sys::avformat_find_stream_info(owner.raw.as_ptr(), std::ptr::null_mut()) };
        owner.complete_discovery(ret)
    }

    pub(super) fn open_source(
        source: Box<dyn crate::MediaByteSource>,
    ) -> Result<Self, FfmpegError> {
        Self::open_source_policy(source, InputPolicy::Local)
    }
    pub(super) fn open_audio_source(
        source: Box<dyn crate::MediaByteSource>,
    ) -> Result<Self, FfmpegError> {
        Self::open_source_policy(source, InputPolicy::Audio)
    }
    pub(super) fn open_audio_headers(
        source: Box<dyn crate::MediaByteSource>,
    ) -> Result<Self, FfmpegError> {
        Self::open_source_policy(source, InputPolicy::AudioHeaders)
    }
    fn open_source_policy(
        source: Box<dyn crate::MediaByteSource>,
        policy: InputPolicy,
    ) -> Result<Self, FfmpegError> {
        let audio_only = !matches!(policy, InputPolicy::Local);
        let avio = avio::CustomAvio::new(source)?;
        let mut options = Options::local()?;
        if audio_only {
            // Remote bytes are admitted only to the qualified audio demuxers.
            // No nested file/network URL may be opened by a playlist/container.
            for (key, value) in [
                (c"format_whitelist", c"mov,mp3,flac"),
                (c"protocol_whitelist", c""),
                (c"codec_whitelist", c"aac,mp3,mp3float,flac"),
            ] {
                // SAFETY: local exclusively owned dictionary; av_dict_set copies
                // static NUL-terminated strings and retains no Rust borrow.
                let ret =
                    unsafe { sys::av_dict_set(&mut options.raw, key.as_ptr(), value.as_ptr(), 0) };
                if ret < 0 {
                    return Err(native_error(Operation::ConfigureInput, ret));
                }
            }
        }
        // SAFETY: no arguments; null is checked before touching the allocation.
        let mut raw = unsafe { sys::avformat_alloc_context() };
        if raw.is_null() {
            return Err(FfmpegError::AvioAllocation);
        }
        // SAFETY: exclusive preallocated context; custom pb stays alive across
        // open, discovery, demux close and all failures. NULL URL requests actual
        // byte probing without a filename/extension hint.
        let ret = unsafe {
            (*raw).pb = avio.raw();
            (*raw).flags |= sys::AVFMT_FLAG_CUSTOM_IO;
            sys::avformat_open_input(
                &mut raw,
                std::ptr::null(),
                std::ptr::null(),
                &mut options.raw,
            )
        };
        if ret < 0 {
            // n8.1.3 frees/nulls raw on open failure, leaving CUSTOM_IO to us.
            avio.check()?;
            return Err(native_error(Operation::OpenInput, ret));
        }
        crate::source_event(10, 1);
        let owner = Self {
            raw: NonNull::new(raw).ok_or(FfmpegError::InvalidMetadata)?,
            source: Rc::new(()),
            avio: Some(avio),
            _confined: PhantomData,
        };
        owner.check_source()?;
        // Attached pictures are available from the headers. Artwork lookup
        // does not need to read audio packets or initialize discovery codecs.
        if matches!(policy, InputPolicy::AudioHeaders) {
            return Ok(owner);
        }
        if audio_only {
            // Refuse ambiguous streams before find_stream_info can initialize
            // temporary discovery decoders for multiple audio streams.
            let info = owner.snapshot()?;
            if info
                .streams
                .iter()
                .filter(|s| s.kind == crate::StreamKind::Audio)
                .count()
                != 1
            {
                return Err(FfmpegError::UnsupportedChannelLayout);
            }
        }
        // SAFETY: exclusive, live opened context. Opaque/source remain owned.
        let ret =
            unsafe { sys::avformat_find_stream_info(owner.raw.as_ptr(), std::ptr::null_mut()) };
        owner.complete_discovery(ret)
    }

    pub(super) fn check_source(&self) -> Result<(), FfmpegError> {
        self.avio.as_ref().map_or(Ok(()), avio::CustomAvio::check)
    }

    fn complete_discovery(self, ret: i32) -> Result<Self, FfmpegError> {
        self.check_source()?;
        if ret < 0 {
            // Moving self into this method guarantees Drop on the error branch.
            Err(native_error(Operation::FindStreamInfo, ret))
        } else {
            Ok(self)
        }
    }

    #[cfg(feature = "diagnostics")]
    pub(super) fn io_snapshot(&self) -> (i32, i64) {
        // SAFETY: live input uniquely owns its custom or direct pb; read-only
        // aggregate snapshot, not a pointer API and not part of production.
        unsafe {
            let pb = (*self.raw.as_ptr()).pb;
            if pb.is_null() {
                (0, 0)
            } else {
                ((*pb).buffer_size, (*pb).bytes_read)
            }
        }
    }

    pub(super) fn library_tags(
        &self,
        index: StreamIndex,
    ) -> Result<crate::LibraryTagSnapshot, FfmpegError> {
        // SAFETY: live thread-confined context; stream index and array bounds checked.
        let c = unsafe { self.raw.as_ref() };
        if index.as_usize() >= c.nb_streams as usize || c.streams.is_null() {
            return Err(FfmpegError::InvalidMetadata);
        }
        // SAFETY: checked live stream array; no mutation concurrent with this borrow.
        let stream = unsafe { (*c.streams.add(index.as_usize())).as_ref() }
            .ok_or(FfmpegError::InvalidMetadata)?;
        // SAFETY: codec parameters are owned by that live stream.
        let p = unsafe { stream.codecpar.as_ref() }.ok_or(FfmpegError::InvalidMetadata)?;
        if p.extradata_size < 0 || p.extradata_size > 65536 {
            return Err(FfmpegError::InvalidMetadata);
        }
        let extra_data = if p.extradata_size == 0 {
            Vec::new()
        } else {
            if p.extradata.is_null() {
                return Err(FfmpegError::InvalidMetadata);
            }
            // SAFETY: FFmpeg owns extradata_size initialized bytes for live codecpar.
            unsafe { std::slice::from_raw_parts(p.extradata, p.extradata_size as usize) }.to_vec()
        };
        let mut tags = Vec::new();
        let mut total = 0;
        for dictionary in [stream.metadata, c.metadata] {
            let mut previous = std::ptr::null_mut();
            loop {
                // SAFETY: dictionary/entry lifetime is tied to the live context, empty key iterates all keys.
                let entry = unsafe {
                    sys::av_dict_get(
                        dictionary,
                        c"".as_ptr(),
                        previous,
                        sys::AV_DICT_IGNORE_SUFFIX as i32,
                    )
                };
                if entry.is_null() {
                    break;
                }
                // SAFETY: non-null entry returned by av_dict_get has valid terminated key/value.
                let e = unsafe { &*entry };
                if e.key.is_null() || e.value.is_null() {
                    return Err(FfmpegError::InvalidMetadata);
                }
                // SAFETY: FFmpeg dictionary strings remain terminated and alive during this snapshot.
                let key = unsafe { CStr::from_ptr(e.key) }
                    .to_str()
                    .map_err(|_| FfmpegError::InvalidMetadata)?;
                // SAFETY: same ownership/termination contract as key above.
                let value = unsafe { CStr::from_ptr(e.value) }
                    .to_str()
                    .map_err(|_| FfmpegError::InvalidMetadata)?;
                total += key.len() + value.len();
                if tags.len() >= 512 || total > 65536 || value.len() > 4096 {
                    return Err(FfmpegError::InvalidMetadata);
                }
                tags.push((key.to_owned(), value.to_owned()));
                previous = entry;
            }
        }
        Ok(crate::LibraryTagSnapshot {
            tags,
            sample_rate: p.sample_rate.max(0) as u32,
            channels: p.ch_layout.nb_channels.max(0) as u32,
            extra_data,
        })
    }
    pub(super) fn attached_picture(&self, max_bytes: usize) -> Option<Vec<u8>> {
        // SAFETY: the context and its stream array are owned by self and only read here.
        let context = unsafe { self.raw.as_ref() };
        if context.nb_streams as usize > MAX_STREAMS || context.streams.is_null() {
            return None;
        }
        (0..context.nb_streams as usize).find_map(|index| {
            // SAFETY: the index is within the live stream array; the stream may be null.
            let stream = unsafe { (*context.streams.add(index)).as_ref() }?;
            let picture = &stream.attached_pic;
            if stream.disposition & sys::AV_DISPOSITION_ATTACHED_PIC == 0
                || picture.data.is_null()
                || picture.size <= 0
                || picture.size as usize > max_bytes
            {
                return None;
            }
            // SAFETY: the live AVStream owns these initialized packet bytes. Copy them
            // before returning so callers do not borrow the demuxer or the packet.
            Some(unsafe { std::slice::from_raw_parts(picture.data, picture.size as usize) }.to_vec())
        })
    }

    pub(super) fn snapshot(&self) -> Result<MediaInfo, FfmpegError> {
        // SAFETY: self owns a live context; snapshot only reads and creates no
        // reference that outlives this call. No mutable access occurs concurrently.
        let context = unsafe { self.raw.as_ref() };
        let count = context.nb_streams as usize;
        if count > MAX_STREAMS || (count != 0 && context.streams.is_null()) {
            return Err(FfmpegError::InvalidMetadata);
        }
        let mut streams = Vec::with_capacity(count);
        for position in 0..count {
            // SAFETY: FFmpeg owns an array of exactly nb_streams stream pointers;
            // position is in range. The parent remains owned throughout snapshot.
            let stream_ptr = unsafe { *context.streams.add(position) };
            let stream_ptr = NonNull::new(stream_ptr).ok_or(FfmpegError::InvalidMetadata)?;
            // SAFETY: the checked non-null stream belongs to the live context;
            // this read-only reference is used only to copy metadata in this call.
            let stream = unsafe { stream_ptr.as_ref() };
            if stream.index < 0 || stream.index as usize != position {
                return Err(FfmpegError::InvalidMetadata);
            }
            let params = NonNull::new(stream.codecpar).ok_or(FfmpegError::InvalidMetadata)?;
            // SAFETY: codecpar belongs to this live stream and is not mutated;
            // only scalar fields are copied before the context can be closed.
            let params = unsafe { params.as_ref() };
            let kind = match params.codec_type {
                sys::AVMediaType::AVMEDIA_TYPE_AUDIO => StreamKind::Audio,
                sys::AVMediaType::AVMEDIA_TYPE_VIDEO => StreamKind::Video,
                sys::AVMediaType::AVMEDIA_TYPE_SUBTITLE => StreamKind::Subtitle,
                sys::AVMediaType::AVMEDIA_TYPE_DATA => StreamKind::Data,
                sys::AVMediaType::AVMEDIA_TYPE_ATTACHMENT => StreamKind::Attachment,
                _ => StreamKind::Unknown,
            };
            // SAFETY: the codec ID comes from FFmpeg's initialized codecpar;
            // avcodec_get_name returns a static NUL-terminated name even if unknown.
            let codec_name = unsafe {
                CStr::from_ptr(sys::avcodec_get_name(params.codec_id))
                    .to_string_lossy()
                    .into_owned()
            };
            let time_base =
                (stream.time_base.num > 0 && stream.time_base.den > 0).then_some(TimeBase {
                    numerator: stream.time_base.num,
                    denominator: stream.time_base.den,
                });
            streams.push(StreamInfo {
                index: StreamIndex(position),
                kind,
                codec_name,
                codec_profile: params.profile,
                time_base,
                start_time: timestamp(stream.start_time),
                duration: (stream.duration > 0 && stream.duration != sys::AV_NOPTS_VALUE)
                    .then_some(stream.duration),
                initial_padding: params.initial_padding,
                trailing_padding: params.trailing_padding,
                seek_preroll: params.seek_preroll,
            });
        }
        let duration = (context.duration >= 0 && context.duration != sys::AV_NOPTS_VALUE)
            .then(|| Duration::from_micros(context.duration as u64));
        // No native reference is used after the following C call.
        // SAFETY: the opened context is live and immutable here; null decoder_ret
        // requests stream selection without obtaining/owning a decoder context.
        let audio = unsafe {
            sys::av_find_best_stream(
                self.raw.as_ptr(),
                sys::AVMediaType::AVMEDIA_TYPE_AUDIO,
                -1,
                -1,
                std::ptr::null_mut(),
                0,
            )
        };
        let best_audio_stream = if audio == sys::AVERROR_STREAM_NOT_FOUND {
            None
        } else if audio < 0 {
            return Err(native_error(Operation::SelectAudio, audio));
        } else {
            let index = audio as usize;
            if streams
                .get(index)
                .is_none_or(|s| s.kind != StreamKind::Audio)
            {
                return Err(FfmpegError::InvalidMetadata);
            }
            Some(StreamIndex(index))
        };
        // SAFETY: context owns pb throughout this immutable snapshot; null is
        // allowed for demuxers without an IO context. Only a scalar is copied.
        let seekable = unsafe { context.pb.as_ref() }
            .is_some_and(|pb| pb.seekable & sys::AVIO_SEEKABLE_NORMAL != 0);
        // SAFETY: live input owns its non-null, static demuxer descriptor; name
        // is FFmpeg's NUL-terminated static string, copied before owner release.
        let container_name = unsafe {
            let format = context
                .iformat
                .as_ref()
                .ok_or(FfmpegError::InvalidMetadata)?;
            CStr::from_ptr(format.name).to_string_lossy().into_owned()
        };
        Ok(MediaInfo {
            container_name,
            seekable,
            duration,
            streams,
            best_audio_stream,
        })
    }

    pub(super) fn seek(&mut self, index: StreamIndex, target: i64) -> Result<(), FfmpegError> {
        if let Some(avio) = &self.avio {
            avio.clear_interrupt_for_seek();
        }
        self.check_source()?;
        // SAFETY: unique live input owner, validated stream index and timestamps
        // in that stream's time base. max=target selects backward preroll even
        // for demuxers using the av_seek_frame fallback; no BYTE/FRAME flags.
        let ret = unsafe {
            sys::avformat_seek_file(
                self.raw.as_ptr(),
                index.0 as i32,
                i64::MIN + 1,
                target,
                target,
                0,
            )
        };
        self.check_source()?;
        if ret < 0 {
            Err(native_error(Operation::Seek, ret))
        } else {
            Ok(())
        }
    }

    pub(super) fn read(&mut self, packet: &mut PacketOwner) -> Result<bool, FfmpegError> {
        packet.clear();
        self.check_source()?;
        // SAFETY: both owners are live and uniquely mutably borrowed. The packet
        // has been unreferenced; FFmpeg may fill it without aliasing payload users.
        let ret = unsafe { sys::av_read_frame(self.raw.as_ptr(), packet.raw.as_ptr()) };
        if let Err(error) = self.check_source() {
            packet.clear();
            return Err(error);
        }
        if ret < 0 {
            packet.clear();
            return read_result(ret);
        }
        // SAFETY: av_read_frame succeeded, initializing this allocated packet;
        // the context and packet remain owned and no concurrent mutation exists.
        let (raw, count) = unsafe { (packet.raw.as_ref(), self.raw.as_ref().nb_streams as usize) };
        if raw.stream_index < 0 || raw.stream_index as usize >= count || raw.size < 0 {
            packet.clear();
            return Err(FfmpegError::InvalidMetadata);
        }
        packet.info = Some(copy_packet_info(raw));
        packet.source = Some(Rc::clone(&self.source));
        Ok(true)
    }
}

impl Drop for InputOwner {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: no Clone/raw access exists; this is the sole owner of a context
        // successfully opened by FFmpeg. Drop runs once and no child reference escapes.
        unsafe { sys::avformat_close_input(&mut raw) };
        if self.avio.is_some() {
            crate::source_event(11, 1);
        }
    }
}

pub(super) struct PacketOwner {
    raw: NonNull<sys::AVPacket>,
    info: Option<PacketInfo>,
    source: Option<Rc<()>>,
    _confined: PhantomData<Rc<()>>,
}

impl PacketOwner {
    pub(super) fn new() -> Result<Self, FfmpegError> {
        // SAFETY: allocation requires no arguments or prior initialization;
        // a null result is checked before constructing the unique owner.
        let raw = unsafe { sys::av_packet_alloc() };
        let raw = NonNull::new(raw).ok_or(FfmpegError::PacketAllocation)?;
        Ok(Self {
            raw,
            info: None,
            source: None,
            _confined: PhantomData,
        })
    }

    pub(super) fn clear(&mut self) {
        // SAFETY: raw is a live exclusively owned packet. unref is valid for an
        // empty packet and releases payload references without freeing the packet.
        unsafe { sys::av_packet_unref(self.raw.as_ptr()) };
        self.info = None;
        self.source = None;
    }

    pub(super) fn encoded_payload(&self) -> Option<&[u8]> {
        let info = self.info?;
        if info.size > 8 * 1024 * 1024 {
            return None;
        }
        // SAFETY: exclusively owned live AVPacket, info updated on successful read; borrow prevents reuse.
        let raw = unsafe { self.raw.as_ref() };
        if raw.data.is_null() {
            return (info.size == 0).then_some(&[]);
        }
        // SAFETY: FFmpeg owns exactly the validated packet size; never exposed mutably.
        Some(unsafe { std::slice::from_raw_parts(raw.data, info.size) })
    }
    pub(super) fn metadata(&self) -> Option<PacketInfo> {
        self.info
    }
}

impl Drop for PacketOwner {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: this sole, non-Clone owner frees the allocated packet exactly
        // once; av_packet_free also unreferences any remaining payload.
        unsafe { sys::av_packet_free(&mut raw) };
    }
}

fn copy_packet_info(raw: &sys::AVPacket) -> PacketInfo {
    let mut size = 0;
    // SAFETY: raw is a live received packet borrowed for the entire snapshot.
    // FFmpeg returns packet-owned side data with its byte size, copied below.
    let skip = unsafe {
        sys::av_packet_get_side_data(
            raw,
            sys::AVPacketSideDataType::AV_PKT_DATA_SKIP_SAMPLES,
            &mut size,
        )
    };
    let sample_skip = if !skip.is_null() && size >= 10 {
        // SAFETY: side data has at least 10 initialized bytes. Unaligned 32-bit
        // copies read only its documented first eight little-endian bytes.
        let (leading, trailing) = unsafe {
            (
                skip.cast::<u32>().read_unaligned(),
                skip.add(4).cast::<u32>().read_unaligned(),
            )
        };
        Some(crate::SampleSkip {
            leading: u32::from_le(leading),
            trailing: u32::from_le(trailing),
        })
    } else {
        None
    };
    PacketInfo {
        sample_skip,
        stream_index: StreamIndex(raw.stream_index as usize),
        pts: timestamp(raw.pts),
        dts: timestamp(raw.dts),
        duration: (raw.duration > 0).then_some(raw.duration),
        size: raw.size as usize,
        flags: raw.flags as u32,
        keyframe: raw.flags & sys::AV_PKT_FLAG_KEY != 0,
    }
}

fn timestamp(value: i64) -> Option<i64> {
    (value != sys::AV_NOPTS_VALUE).then_some(value)
}

fn read_result(ret: i32) -> Result<bool, FfmpegError> {
    if ret == sys::AVERROR_EOF {
        Ok(false)
    } else if ret < 0 {
        let error = native_error(Operation::ReadPacket, ret);
        if ret.checked_neg().is_some_and(|errno| {
            std::io::Error::from_raw_os_error(errno).kind() == std::io::ErrorKind::WouldBlock
        }) {
            match error {
                FfmpegError::Native(e) => Err(FfmpegError::WouldBlock(e)),
                other => Err(other),
            }
        } else {
            Err(error)
        }
    } else {
        Ok(true)
    }
}

fn native_error(operation: Operation, code: i32) -> FfmpegError {
    // Avoid negation overflow inside error helpers for an impossible errno value.
    if code == i32::MIN {
        return FfmpegError::Native(NativeError {
            operation,
            code,
            description: "unrecognized FFmpeg error".into(),
        });
    }
    let mut buffer = [0 as std::ffi::c_char; 128];
    // SAFETY: buffer is writable for its stated length and is exclusively owned;
    // av_strerror writes a terminated message on success. No input string is passed.
    let ret = unsafe { sys::av_strerror(code, buffer.as_mut_ptr(), buffer.len()) };
    let description = if ret == 0 {
        // SAFETY: successful av_strerror wrote a NUL inside the live buffer.
        unsafe { CStr::from_ptr(buffer.as_ptr()) }
            .to_string_lossy()
            .into_owned()
    } else {
        "unrecognized FFmpeg error".into()
    };
    FfmpegError::Native(NativeError {
        operation,
        code,
        description,
    })
}

pub(super) fn linked_versions() -> LinkedVersions {
    // SAFETY: these no-argument diagnostic APIs have no caller-owned resources
    // or initialization preconditions; returned integer versions are copied.
    let values = unsafe {
        [
            sys::avformat_version(),
            sys::avcodec_version(),
            sys::avutil_version(),
            sys::swresample_version(),
        ]
    };
    LinkedVersions {
        avformat: LibraryVersion::unpack(values[0]),
        avcodec: LibraryVersion::unpack(values[1]),
        avutil: LibraryVersion::unpack(values[2]),
        swresample: LibraryVersion::unpack(values[3]),
    }
}

pub(super) fn header_versions() -> LinkedVersions {
    LinkedVersions {
        avformat: LibraryVersion {
            major: sys::LIBAVFORMAT_VERSION_MAJOR as u32,
            minor: sys::LIBAVFORMAT_VERSION_MINOR as u32,
            micro: sys::LIBAVFORMAT_VERSION_MICRO as u32,
        },
        avcodec: LibraryVersion {
            major: sys::LIBAVCODEC_VERSION_MAJOR as u32,
            minor: sys::LIBAVCODEC_VERSION_MINOR as u32,
            micro: sys::LIBAVCODEC_VERSION_MICRO as u32,
        },
        avutil: LibraryVersion {
            major: sys::LIBAVUTIL_VERSION_MAJOR as u32,
            minor: sys::LIBAVUTIL_VERSION_MINOR as u32,
            micro: sys::LIBAVUTIL_VERSION_MICRO as u32,
        },
        swresample: LibraryVersion {
            major: sys::LIBSWRESAMPLE_VERSION_MAJOR as u32,
            minor: sys::LIBSWRESAMPLE_VERSION_MINOR as u32,
            micro: sys::LIBSWRESAMPLE_VERSION_MICRO as u32,
        },
    }
}

#[cfg(test)]
mod tests {
    #![forbid(unsafe_code)]
    use super::*;

    #[test]
    fn nop_timestamp_and_empty_packet_metadata_are_absent() {
        let mut packet = PacketOwner::new().unwrap();
        assert!(packet.metadata().is_none());
        packet.clear();
        assert!(packet.metadata().is_none());
        assert_eq!(timestamp(sys::AV_NOPTS_VALUE), None);
        assert_eq!(timestamp(0), Some(0));
        assert_eq!(timestamp(-42), Some(-42));
    }

    #[test]
    fn read_status_distinguishes_eof_again_and_error() {
        assert_eq!(read_result(sys::AVERROR_EOF), Ok(false));
        #[cfg(target_os = "linux")]
        assert!(matches!(read_result(-11), Err(FfmpegError::WouldBlock(_))));
        assert!(matches!(
            read_result(sys::AVERROR_INVALIDDATA),
            Err(FfmpegError::Native(_))
        ));
        assert!(matches!(read_result(i32::MIN), Err(FfmpegError::Native(_))));
    }

    #[test]
    fn stream_info_failure_drops_already_opened_context() {
        let _guard = INPUT_TEST_LOCK.lock().unwrap();
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/audio.m4a");
        #[cfg(target_os = "linux")]
        let before = std::fs::read_dir("/proc/self/fd").unwrap().count();
        for _ in 0..1000 {
            let owner =
                InputOwner::open_source(Box::new(crate::FileByteSource::open(&path).unwrap()))
                    .unwrap();
            assert!(matches!(
                owner.complete_discovery(sys::AVERROR_INVALIDDATA),
                Err(FfmpegError::Native(NativeError {
                    operation: Operation::FindStreamInfo,
                    ..
                }))
            ));
        }
        #[cfg(target_os = "linux")]
        assert_eq!(std::fs::read_dir("/proc/self/fd").unwrap().count(), before);
    }
}
