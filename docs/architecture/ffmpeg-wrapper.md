# AE2.4: FFmpeg decode and canonical PCM conversion boundary

The production Python/VLC/Qt player remains independent. Engine continues to depend only on core. This wrapper and decoder are exercised by native tests/tools only.

```text
liteplayer-engine → liteplayer-core
        │ future edge, absent in AE2.3
        ▼
liteplayer-ffmpeg safe API
        ▼
private ffi module (all our unsafe)
        ▼
installed dynamic FFmpeg avformat / avcodec / avutil / swresample
```

## Binding and environment

Exactly pinned ffmpeg-sys-next 9.0.1, default features disabled, avformat/avcodec/swresample enabled. The maintained raw binding generates layouts from the installed headers; its FFmpeg 8.1 detection, successful compile/link/version probe, and library paths were verified before implementation. No hand-written C struct layouts, second binding, high-level wrapper, static bundle or FFmpeg source build exists. The alternative rusty_ffmpeg system path expects development metadata for seven libraries and is not used.

The host uses Fedora 44 x86_64, Rust/Cargo 1.99.0, FFmpeg 8.1.3, avformat 62.12.103, avcodec 62.28.103 and avutil 60.26.103 and swresample6.3.103. Only the four explicitly approved Fedora devel packages were installed by the user; runtime and Qt remain unchanged. Bindgen uses existing libclang 18.1.1 via a command-scoped LIBCLANG_PATH and installed GCC includes via BINDGEN_EXTRA_CLANG_ARGS. This is a build-only prerequisite, not a Python runtime dependency. The lockfile records Rust dependencies; offline checks work after dependencies have been fetched.

InputContext::open_local and Packet::new reject ABI-incompatible runtime libraries before any native layout is inspected: each library needs the header's major version and an equal or newer minor/micro (`LibraryVersion::runtime_compatible_with`). Exact equality is kept only where behaviour is certified per build, such as the libswresample profile for bounded 44.1 kHz seek. linked_versions and header_versions expose safe copied diagnostics. ldd must independently confirm the actual libraries rather than inferring them from the CLI or Qt.

## Ownership

```text
InputContext → private InputOwner → owns one AVFormatContext
          └─ MediaInfo/StreamInfo copied into owned Rust values
Packet → private PacketOwner → owns one AVPacket
                         └─ reference-counted encoded payload remains private
Drop InputOwner → avformat_close_input
Drop PacketOwner → av_packet_free (also unreferences remaining payload)
Drop Options → av_dict_free for leftover options
```

None of the owners implements Clone. Rc phantom markers make input and packet neither Send nor Sync; four compile-fail doc tests check that contract. No unsafe Send/Sync implementation exists. No raw pointer, native enum, borrowed stream, payload slice or raw decoder context/frame is public. MediaInfo snapshots can outlive input. Packet may outlive input because FFmpeg documents read packets as reference counted; both destruction orders are tested. Reuse unreferences previous data first and replaces copied metadata only on successful read. Error/EOF/clear remove stale metadata.

Opening uses avformat_open_input followed by avformat_find_stream_info. FFmpeg frees and nulls the context on open failure. After successful open, a Rust owner immediately exists; discovery/metadata/selection failure drops that owner. A forced discovery-failure branch is exercised 1000 times after a real successful open, with stable FD count. It is reported as fault injection, not as a naturally occurring parser failure.

## Safe API and policy

- InputContext::open_local(&Path), media_info(), select_audio(), read_packet(&mut Packet).
- Packet::new(), clear(), metadata() return allocation state or copied scalar metadata only.
- MediaInfo contains optional duration, at most 256 copied streams, optional best-audio index.
- StreamInfo contains strong StreamIndex, safe StreamKind, static codec identity copied to String, optional positive TimeBase.
- PacketInfo contains validated stream index, optional PTS/DTS/duration in stream ticks, size, flags/keyframe. NOPTS maps to None.
- ReadPacket::Available, ReadPacket::Eof, typed Err are distinct. EAGAIN is WouldBlock, not EOF. EOF remains stable on repeated reads.
- Valid video-only containers open successfully; select_audio returns NoAudioStream. Native failures preserve operation, numeric code and av_strerror description. Errors do not contain input paths or metadata.

Canonicalized regular file paths prevent a protocol-looking relative filename from becoming a URL. Unix paths preserve bytes exactly, including non-UTF8; non-Unix builds require a UTF8 path and are not certified. protocol_whitelist=file is supplied before open so nested demuxer network references are denied; a synthetic local HLS playlist with an HTTP reference is rejected. Files must remain stable during open/read; this API is not a filesystem race sandbox. The immutable stream snapshot is taken once; late-discovered indexes absent from it are rejected rather than exposed. Native FFmpeg stderr logging is not globally modified, so the caller still controls process-level log policy; wrapper errors remain sanitized.

## Unsafe review and scope

lib.rs denies unsafe and relaxes it only for private ffi. All safe modules forbid unsafe. unsafe_op_in_unsafe_fn and Clippy undocumented_unsafe_blocks are denied. Each site has a concrete SAFETY explanation. The current site inventory and validation evidence are in tests/artifacts/audio_engine_v2/ae2.4/; binding/dependency/license audits remain in the historical ae2.2/ artifacts.

libavcodec is used for av_packet_alloc/unref/free, codec names and version diagnostics. AE2.2 did not create AVCodecContext/AVFrame; AE2.3 now adds them behind the same private boundary. Native decoded metadata is public; sample buffers remain private. The required FFmpeg stream-info discovery may internally inspect/decode frames according to its documented implementation; it yields no decoded audio to this wrapper. AE2.4 adds canonical PCM conversion below. There is no output/device, network transport, thread/async runtime, seek, engine integration or Python bridge. No audio device is opened; AE2.5 ring buffering is deferred.

Fixtures are tiny synthetic AAC/M4A, video-only FFV1/Matroska, truncated M4A, random/empty bytes and a denied network playlist. Their manifest records commands, expected streams, size and SHA-256. CLI is used only to generate fixtures once; tests do not shell out. Certification includes 1000 full drains, 1000 malformed/missing attempts, periodic FD checks and RSS samples after warming caches. RSS spread is a limited retained-growth check, not a proof that every allocation is leak-free. Valgrind is optional and unavailable on this host; no package was installed for it.

## AE2.3 AAC construction and lifetime

Only AAC codec IDs are accepted; AAC-LC is the certified profile. Other discovered audio codecs return UnsupportedCodec before allocation. from_stream borrows input only for lookup/parameter copying. The codec context owns copies of extradata and channel-layout parameters according to avcodec_parameters_to_context; it stores no child stream/parameters pointer. DecoderInfo is copied diagnostic metadata; received frame parameters are authoritative.

```text
InputContext owns format/stream parameters
    └─ parameters copied into AVCodecContext (owned by AudioDecoder)

Packet owns encoded buffers + private origin tag
    └─ send_packet(&Packet): Accepted → FFmpeg references/copies data
    └─ Packet may clear/drop; NeedDrain → keep packet for retry

DecodedAudioFrame owns received AVFrame buffer references
    └─ may clear/drop independently, including after decoder/input drop
```

Origin tags are empty Rc identities, not pointers to a context or orchestration SourceId. Decoder/packet sharing a tag does not keep an InputContext open. Empty/foreign-input/wrong-stream packets are rejected so they cannot accidentally signal flush or be fed to the wrong codec configuration. Decoder construction failures have an allocated owner guard; Drop avcodec_free_context runs on each error. Frame allocation checks null; clear unrefs, Drop frees. Test-only thread-local counters verify 200 codec allocations/frees across forced construction-stage errors and 100 frame allocations/frees; no allocator monkeypatch or production instrumentation exists.

## Send, receive and flush

AudioDecoder starts AcceptingPackets. Accepted sends fully consume/reference packet input; NeedDrain is EAGAIN and leaves the packet unconsumed. receive_frame yields 0..N FrameReady then NeedInput (EAGAIN), or a typed native failure. A packet is not assumed to produce a frame immediately: the synthetic M4A's first priming packet needs more input.

After demux EOF, call flush (explicit null packet). Started means it was accepted and state becomes Flushing. NeedDrain means it was not accepted: receive output, retry the same flush request. Normal send is permitted only while AcceptingPackets. Repeat flush returns AlreadyFlushing/AlreadyDrained without another C call. Successful drain eventually yields decoder EOF and sets Drained; subsequent receive clears the frame and returns stable Eof. Unexpected receive EAGAIN after accepted flush is a typed InvalidDecoderState because the strict FFmpeg drain contract needs no further input. Hard decode errors preserve native operation/code; no Player policy is applied.

## Decoder-native frame metadata

DecodedAudioFrame is not LitePlayer canonical PCM.

Metadata copies sample_rate, strong SampleFormat (including planar/packed forms and Unknown integer), modern channel count/layout description, nb_samples, optional PTS/duration and time base. AVFrame.format is read as its native integer; unknown values are never transmuted into a Rust enum. Unknown format has unknown plane count; only presence/bounds of a first buffer are checked without interpreting samples. Known formats validate every audio plane, sensible linesize and allocation bounds using borrowed AVBufferRef; no unchecked sample slice is made. NOPTS stays None, and known PTS ordering is checked only in the synthetic fixture oracle, without assuming zero start.

Native AAC currently emits F32Planar at 48 kHz stereo; no FLTP→interleaved conversion, resampler, ring buffer, output or clock exists. The 0.2 s source yields 10240 samples/channel (0.213333 s), with 640-sample padding discrepancy. Fixture duration tolerance is two observed maximum frame sizes: one priming/edit boundary and one final padding boundary, not an arbitrary duration percentage or fixed universal 1024-frame assumption. Ten frames precede flush; zero delayed frames are observed and accepted. Mixed AAC/video filtering skips two video packets; non-AAC WAV returns UnsupportedCodec. Corrupted AAC payload returns typed SendPacket error; truncated M4A fails demux. Tests allow native damage concealment if another runtime legitimately reaches EOF.

The diagnostic decode-inspect example prints metadata/counts only, never samples, and is excluded from Python distributions. AAC full decode stress runs 1000 cycles after warmup with periodic FD/RSS checks. Eight compile-fail tests now cover all four !Send/!Sync owners. Native decoder thread_count=1/thread_type=0 explicitly disables decoder worker threading. Cargo.lock/dependencies and the actual crate graph remain unchanged.

## AE2.4 AudioConverter and canonical PCM

PCM domain types are in core. PcmBlock is Rust-owned f32 interleaved (L0 R0 L1 R1…), explicit nonzero rate and Mono/Stereo layout, with frames as per-channel time units and samples=frames×channels. Fixed Box storage is initialized at construction and reused; max32768 frames/default4096. No FFmpeg pointer/lifetime, PTS or redundant sample-format flag lives in core. PcmBlock is Send+Sync/non-Clone, independent after frame/converter/decoder/input drop.

AudioConverter::new(ConverterInputFormat,PcmFormat), from_frame(frame,target_rate), convert_into(frame,block), flush_into(block), state/input_format/output_format. Unknown input format, non-Mono/Stereo layout or unsupported rate returns typed errors; rate envelope8–192kHz, certified48→48 and44.1→48. Native channel-layout comparison checks semantic channel order instead of trusting descriptive strings. Layout changes/rate/type changes on later frames return InputFormatChanged; no reset/auto-reinit. No silent rematrix.

SwrContext is non-Clone, checked unique owner. swr_alloc_set_opts2 allocates/configures with modern borrowed layouts; on configure failure FFmpeg frees/nulls before ownership. swr_init runs under an owner guard; Drop swr_free handles subsequent failures. Temporary layouts are unique RAII owners with av_channel_layout_uninit. No child native pointers escape. Defaults are used; no quality/filter/dither/mixing policy is tuned.

Capacity uses swr_get_out_samples, documented as the next swr_convert upper bound including current delay and requested input. No native state change intervenes. Counts are samples per channel (frames), not total f32 length; checked frames×channels×sizeof(f32) and maxblock bounds precede writes. A too-small block returns OutputCapacityOverflow before consuming input and can be replaced/retried. Initialized output is safely resized to capacity and truncated to actual written frames; no Vec::set_len or MaybeUninit.

AcceptingFrames → actual flush → Flushing → zero output → Drained. After decoder EOF, repeatedly call flush_into (null input/count0) to release delayed samples; Produced(n) requires another flush, Drained is stable. New input after flush is InvalidConverterState. For same-rate fixture:10240 decoded sample frames→10240 PCM frames, zero converter-flush frames. For44.1k fixture:9216 decoded sample frames→10032 PCM frames;10014 beforeflush+18duringflush. Rational expected9216×48000/44100=10031.020408…; actual equals ceiling, less than1output-frame difference.

No priming/padding trim is performed. PTS does not determine sample count; no timeline/clock is added. No volume/EQ/clamp/gapless policy. Diagnostics scan finite/peak values only in tests/tools, not converter hot path. Asymmetric stereo oracle copies64native FLTP frames through a test-only private-FFI helper and verifies L/R interleave at1e-6 tolerance; no public native sample access. Guard regions verify the actual bounded native output write.

Tests cover mono, valid unsupported5.1, unknown/rate/output mismatches, fixed-input changes, overflow/bounds, stable drain and independent PCM lifetime. Stress uses1000same-rate +1000resampling cycles after warmup with FD/RSS and fixedcapacity audits. No unsafe Send/Sync; new unsafe stays private ffi/*. Complete evidence:tests/artifacts/audio_engine_v2/ae2.4/. Python production and packaging remain independent. Stop after AE2.4.
