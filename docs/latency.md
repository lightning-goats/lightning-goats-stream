# Live latency investigation, December 24

The installed v16 Shield used HOME, 1080p30 and Auto with a 5 Mbps ceiling. After two adjustments it targeted 3 Mbps, with one publisher connection and no reported retries or overflows. These measurements precede installation of v17.

## Shield

The sample spans roughly 64 seconds. Match each complete camera access unit to a texture by presentation timestamp, then join render, encoder and send events by 30 Hz slot. Use the Shield monotonic clock throughout. The input timestamp is taken after RTSP reception, so this excludes camera capture, compression and Wi-Fi transit. TV latch is a compositor timestamp. A completed socket write does not prove arrival at LG1 or playback.

| Interval | Samples | Median | p95 |
| --- | ---: | ---: | ---: |
| Input to render wake | 1,908 | 239 ms | 245 ms |
| Input to TV compositor latch | 1,905 | 256 ms | 265 ms |
| Render wake to AVC output | 1,914 | 9 ms | 12 ms |
| Input to AVC output | 1,908 | 249 ms | 255 ms |
| Input to write completion, every 30th slot | 64 | 324 ms | 649 ms |
| Input to write completion, frames above 80 kB | 71 | 538 ms | 657 ms |

The sender logs every 30th slot plus writes taking at least 50 ms. Periodic sampling can align with the two-second keyframe cycle. Neither send row represents every frame. There were 32 writes longer than 250 ms. Local delay exceeded 200 ms in 12 of 65 status samples. LG1 acknowledgment overdue time peaked at 19 ms in those samples. Between samples, additional delays are possible.

## Network and playback

In 25 TCP snapshots over about 20 seconds, HOME to LG1 had median RTT 79 ms, p95 RTT 87 ms and at most 934 bytes unsent. LG1 to YouTube had median RTT 1 ms and no sampled unsent bytes. LG1 to zap.stream had median RTT 87 ms and up to 77,015 unsent bytes. Keep socket-specific BBR and check zap backlog over a longer run before tuning. YouTube's public player reported ultra-low latency. The public zap playlist returned HTTP 403. Viewer delay remains unmeasured.

## Off-air trials in order

1. Compare 240 and 200 ms of common camera playout lead, keeping audio and video on one timeline. In two historical hour-long 1080p runs, 9 of 216,593 matched inputs had less than 40 ms between arrival and actual decoder release. At an 80 ms reduction that count grows to 184. This estimates timing exposure only. Decoder processing also needs time. Check late releases, repeats, audio drift and preview smoothness over at least an hour.
2. Compare current pacing with up to 32 KiB of burst credit earned only while healthy and idle between frames. Clear credit on stalls, reconnects and backpressure. Keep the sustained rate cap. A simple FIFO replay of the measured frame sizes and encoder timestamps at 5,980 kbps, adding 600 bytes per frame for audio and overhead, estimated input-to-write p95 of 566 ms without credit and 522 ms with credit. This idealized model ignores TLS, scheduler jitter and downstream congestion. Compare actual LG1 arrival delay and both outgoing queues to rule out moving the backlog downstream.
3. Test recovery from 3 Mbps separately. V17 tolerates short local spikes only for the 4 to 5 Mbps step. Below 4 Mbps, any delay above 200 ms still resets the 30-second timer. Replay recurring large frames and downstream congestion separately before relaxing recovery. Keep immediate downshifts and overflow protection. A higher target can enlarge bursts.
4. For glass-to-glass timing, record a common visible clock or timed motion at the camera and both viewers. Compare median and p95 delay, buffering, A/V sync and reconnects under matching conditions. Keep provider tests separate from private relay trials.

## V18 staging results

Version 18 implements the 200 ms LAN lead, 32 KiB pacing allowance and bounded recovery below 4 Mbps. ADB loopback fixtures retain 360 ms. No changes to the camera or relay hosts are needed.

An offline replay used the compiled release RelayPacer, a simulated clock and a sink with no network delay. It used the same encoder output times and sizes as above with 600 bytes added per frame, a 5,980 kbps cap, timely receipts and no credit for frames queued over 200 ms. For 1,908 frames with matched input timestamps, strict spacing produced 261.8 ms median and 563.7 ms p95 from input to write completion. With credit these were 251.7 and 519.9 ms. Both trials retained the original input timestamps and playout lead. These numbers isolate pacing only and exclude provider playback.

Release tests cover recovery through short periodic bursts at both ceilings, sustained or excessive pressure, missing samples, late acknowledgments, overflow at minimum rate, capped credit, blocked writes and timing of LAN and loopback sources. Hardware and provider measurements are still pending. Compare deltas in the release counters from [the build guide](build.md), especially lateDecode, repeats, missed, monitorDrops and audioOverflow. TV monitor counters measure local playback only.

## V19 sender optimization

The release build skips per-frame diagnostic strings, native display timestamp queries and diagnostic TCP file descriptor duplication. The operator counters, relay receipts, congestion controller and TV rendering remain active. The debug control socket and detailed event traces are for lab builds only.

One RTMP writer now reuses one media buffer for video and audio. Only its current payload length is used for RTMP chunking and acknowledgment accounting. Unit tests cover switching from a large IDR to short audio and video packets, multiple NALs, parameter-set filtering, malformed lengths and extended timestamps.

A Fedora JVM replay generated 1,914 synthetic single-NAL video packets using the recorded frame sizes. All payloads matched a reconstruction of the previous packing path. After warming the buffer, the old packing loop allocated about 72 MB per pass and the new loop less than 2 KB, as measured by the JVM thread allocation counter. These figures exclude the encoder, input packet allocation, network writes and Android runtime overhead.

A separate simulation repeated the recorded timing sequence five times. It scaled the frame lengths in proportion to target bitrate from 3 Mbps and added 600 bytes per frame. With prompt receipts the compiled controller reached 3.5 Mbps at 30 seconds, 4 at 60 seconds and 5 at 180 seconds under the higher ceiling. Injecting 900 ms of overdue acknowledgments for one second at 205 seconds caused a one-step reduction at both ceilings. A deterministic 210-second case in AdaptiveRateTest exercises this interaction without private data. Keep the existing thresholds until hardware tests measure actual queue delay and throughput. The replay cannot predict Wi-Fi or provider performance.

## V20 rendering

The HTML compositor now calculates the two affine texture transforms and aspect correction at the four vertices. It interpolates the coordinates in high precision. Camera sampling, premultiplied alpha, aspect bars, program resolution, clocks and HTML cadence are unchanged.

When the encoder is active and there is no TV surface, the compositor draws directly into the encoder surface. This skips one full 1080p texture copy per encoded frame. With the preview attached, a shared frame still feeds both consumers. TV power alone may leave the Android surface attached. Use the **Detach preview** control to explicitly exercise this path. The TV can rejoin on the next frame without restarting the encoder.

A Fedora off-screen OpenGL ES test used Mesa llvmpipe, two external textures and 1920 × 1080 synthetic patterns. It compared both v20 paths with v19. Direct rendering matched all channels exactly with the overlay hidden, visible, letterboxed and pillarboxed. A fractional crop differed by one level in 133 of 8,294,400 channels. The shared path also stayed within one level in all five cases.

Each of four rounds timed 45 frames per path in rotating order, waiting for the renderer after each frame. Median round means were 6.16 ms for v19, 5.78 ms for v20 with the shared frame and 3.41 ms for direct rendering. These software timings exclude WebView painting, video codecs, TV window swaps and networking. They cannot predict Tegra GPU timing or viewer delay.

On the Shield, compare the numeric counters from the build guide while attached, detached and reattached. Check that directRenderFrames advances only while detached and encoding, that sentVideo and overlayLatches continue at the program rate, and that swaps resume on reattachment. Check the received picture for orientation, aspect ratio and overlay alignment across the transition.

## V21 camera input

The video RTP reader now transfers ownership of the assembled compressed picture to the decoder input thread. It reuses up to four buffers per track, including the current writer, with a 512 KiB retention limit per buffer. A decoder backlog triggers an exact-size copy when no buffer is available. Larger buffers leave the pool. The decoder copies only the active bytes into MediaCodec before returning the array. Packet sequence checks still run on every fragment, while video timestamp mapping runs once per distinct consecutive RTP timestamp. Audio and playout lead are unchanged.

A Fedora JVM comparison ran the compiled v20 and v21 readers on six passes of 1,800 synthetic H.264 frames each, fragmented into 1,400-byte payloads, including a 245,000-byte keyframe every 60 frames. A synchronous consumer copied each assembled compressed frame into a direct buffer. Every timestamp matched the expected 30 fps timeline and all passes returned the same CRC32. After warm-up, thread allocations per simulated minute were about 33.06 MB for v20 and 0.14–0.15 MB for v21. This measures input-path allocation churn with a prompt consumer. It excludes device decoding and does not predict total memory use or viewer latency.

Separate release tests cover concurrent ownership transfer across 2,000 frames, pool exhaustion, duplicate release, a fragmented 600 kB picture and timestamp wrap. Hardware validation should compare GC activity, late decoder releases, repeated frames and A/V sync on the same 1080p camera profile.

## V22 audio processing

The Shield reported 16 kHz mono camera audio while broadcasting with the TV muted. When both channels share the current and preceding sample, the resampler now computes the interpolated value once and packs both channels into one little-endian write. Distinct channels retain independent interpolation. The output clock, AAC settings and monitor tap after encoder submission are unchanged.

The muted TV worker now blocks until a fresh monitor block arrives or shutdown interrupts the wait. With sound on, the timed wait still permits speaker shutdown when camera packets stop. A Fedora JVM test with a simulated AudioTrack accepting 1,024 bytes at a time measured 50 timed waits per muted second before and zero after. Both paths completed 20 unmute and mute cycles, accepted exactly 81,920 bytes and stopped cleanly.

In the final Fedora microbenchmark, median interpolation and packing time across nine passes of 60 seconds of 16 kHz mono input went from 15.50 to 11.91 ms. Distinct stereo measured 15.65 and 15.92 ms. This is a small CPU saving in one routine, with no measured viewer latency change. The release test compares exact PCM bytes across five rates, channel transitions and drift corrections. Confirm real HDMI mute and resume, broadcast audio continuity and A/V sync on the Shield after installation.

## V23 relay write batching

On the live v22 session, 100 staggered samples over roughly 52 seconds showed median queue age 0 ms, p95 353 ms and maximum 428 ms. Eleven exceeded 200 ms. No sampled acknowledgment was overdue, but these snapshots cannot rule out short delays between observations. The target remained 4 Mbps. No additional missed program slots, late decoder releases or video repeats appeared during the sample. HTML repeated once.

V23 keeps the first 2,360-byte write small to detect a blocked socket. When healthy, up to four subsequent chunks can share a TLS write if existing pacing credit already makes them due together. There is no wait to collect data. The pacing cap, credit allowance and adaptive thresholds are unchanged.

A Fedora replay used the prior 1,914 encoded frame sizes and timestamps, scaled from 3 Mbps with 600 bytes added per frame, the 5,980 kbps pacing cap and a simulated sink. The number of calls into the sink changed as follows.

| Modeled video rate | V22 calls | V23 calls | Reduction |
| --- | ---: | ---: | ---: |
| 3 Mbps | 11,711 | 9,563 | 18.3% |
| 4 Mbps | 15,068 | 12,537 | 16.8% |
| 5 Mbps | 18,419 | 15,947 | 13.4% |

Total bytes and timing checksums matched. A separate unit test compares the scheduled time of every byte at five pacing rates. These results measure calls into the output stream. Actual network packet counts, CPU usage and end-to-end delay need a hardware comparison.

The read-only counters include ceilingKbps, recoveryMs and recoveryDelayMs. The recovery reset counters distinguish a missing sample interval, overdue LG1 acknowledgment, high queue age, sustained burst and exhausted delay budget. Each counts an interrupted recovery attempt once. Connection changes, overflows and successful rate changes also clear progress and are separate from those five counters.

## Local optimization measurements after v23

The H.264 Annex B parser now skips three candidate start positions when the third byte is neither zero nor one. A test compares 1,000 inputs containing mixed three- and four-byte prefixes and zero-heavy data against a bytewise reference. The relay pacer uses primitive nanosecond timestamps and callbacks. Media counters stay numeric until a snapshot is requested. TV diagnostics format a consistent sample after releasing the shared lock, and unchanged status labels skip view updates.

A Fedora JVM microbenchmark compared the v23 classes with the local changes. Each run used 1,914 recorded frame sizes and timings scaled to 4 Mbps, seeded synthetic video bytes, a simulated output sink and 12 counter increments per frame. The medians below are from the final run of nine passes following five warm-up passes.

| Operation | v23 time per pass | Local time per pass |
| --- | ---: | ---: |
| H.264 payload packing | 27.29 ms | 8.78 ms |
| Relay pacing | 0.69 ms | 0.46 ms |
| Counter increments | 0.62 ms | 0.51 ms |

Both senders issued 12,537 writes with matching timing checksums. The pacing and counter loops together allocated about 2.4 MB per pass on v23 and under 1 KB in the local run, excluding startup, snapshots, the codec and TLS. These microbenchmarks do not measure Shield performance, TV presentation or viewer latency.

## Local encoded buffer reuse after v24

The live v24 sample averaged 5.06 Mbps video over about 31 seconds. The renderer, TV and HTML layer each produced 917 frames with no new missed slots, late decoder releases, HTML repeats or publish retries. This short observation describes the installed version only.

The local change reuses arrays for compressed AVC and AAC between MediaCodec and the RTMP writer. It consumes just the codec output slice and returns storage once the RTMP payload has its own copy, before pacing or network waits. A cache miss allocates an exact-size array without waiting. Large outliers bypass reuse. The two caches together can retain up to 1,448 KiB of idle payload storage per encoder pair, separate from queued packets. The optional lab muxer retains independent ownership.

A Fedora JVM replay used 1,914 synthetic AVC packets sized from the recorded trace scaled to 5 Mbps, plus 2,747 synthetic AAC-sized packets. It modeled a paced output sink and up to 58 queued packets. Across seven passes both versions produced 40,979,817 payload bytes per pass with matching CRC32 and write timing checksums. After warm-up, thread allocations in the copy, packing and simulated sending loop fell from 41,242,024 to 223,728 bytes per pass. This measures allocation churn, not total RAM usage or Shield latency. Tests cover slice offsets, changing packet lengths, concurrent reuse, oversized buffers and mux ownership. No device deployment was performed for this change.

## Local H.264 scan after buffer reuse

The Annex B parser checks four groups of three candidate positions in one loop when the compressed data rules out a start code. Both prefix lengths still use exact checks near a candidate or the end of the packet. Tests cover 2,016 combinations of alignment, prefix lengths and trailing data in addition to the randomized bytewise comparison.

Two Fedora JVM comparisons used 1,914 synthetic video frames sized from the same trace scaled to 5 Mbps. Median packing time over nine passes after five warm-ups changed from 11.18 to 7.23 ms and from 10.29 to 7.25 ms per trace. The combined audio/video replay retained the same payload CRC32, byte count, simulated write timing checksum and peak queue depth. The savings apply to packing on Fedora. Shield CPU and viewer latency remain unmeasured for this change.

## Local RTMP header batching

The connection writer builds each RTMP message header in a reusable 16-byte buffer and writes it once. Extended continuations reuse the timestamp already in that buffer. Tests compare the full byte stream against a field-by-field writer for 80 combinations of chunk size, payload size and message type. They also exercise switching back to short timestamps.

Two Fedora JVM runs replayed 1,914 simulated 5 Mbps video frames with interleaved audio. Each measured 15 passes after eight warm-ups. Median time to frame and buffer the full trace fell from 2.00–2.01 ms to 1.35–1.70 ms for ordinary timestamps, and from 2.93–2.94 ms to 1.52–2.56 ms at a 12-hour offset. Separate paced passes matched byte counts, CRC32, sink calls and timing checksums at each offset. These small CPU savings exclude TLS and network waits. They do not establish a viewer latency improvement.

## Private v25 on the Shield

The signed in-place update included buffer reuse, the H.264 scan and RTMP batching. The 2.64 seconds from install commit request to launch request completion excludes the manual pause and restart. After restart, the installed APK hash matched. Over roughly 24 seconds the renderer, TV and HTML counters each advanced 735 frames. The sender advanced 728 video and 1,047 audio packets with zero publish retries and a 5 Mbps ceiling. Both providers reported live and HOME reported synchronized notes and goal. This checks operation after the switch. It does not measure viewer interruption or isolate performance gains on the Shield.

## Local audio polling after v25

The audio worker keeps its 5 ms queue timeout while awaiting decoder or encoder output. Once both submission counts are balanced it uses a 20 ms timeout. New input wakes the blocking queue immediately. Every wake still drains both codecs. The counts assume one media output per AAC unit or 1,024-frame encoder block. Codecs retaining priming frames can keep the worker on its original schedule. Extra output after the counts balance can wait for the next input or the 20 ms check.

A Fedora JVM replay delivered 100 synthetic queue entries 64 ms apart with modeled 1.1 ms decode and 1.2 ms encode delays. Through the last arrival, timed wakes fell from 1,189 to 396. Both runs completed 99 modeled decodes and 297 encodes, with the last input pending. The 95th-percentile queue wake delay on arrival was 242 and 221 microseconds respectively. These figures measure the queue and simulated work only. Verify actual codec buffering, audio continuity and sync on the Shield before drawing conclusions about power or latency.

## Shield Pro scheduling and composition candidate after v25

The installed v25 baseline uses OMX.Nvidia.h264.decode and OMX.Nvidia.h264.encoder. Between two live observations the renderer advanced 8,179 frames with eight additional HTML repeats, no additional missed slots or late releases and zero publish retries. The target was 5 Mbps at both observations. The new code was not installed.

Only the mdarcy Shield Pro with those matching AVC components requests priority 0 and an operating rate of 30 fps. A failure during configuration, input surface setup or startup releases the attempt and retries the original format on a fresh codec. The camera's existing low-latency request remains in place. The [Android scheduling keys](https://developer.android.com/reference/android/media/MediaFormat#KEY_PRIORITY) are hints. The realtimeEncoder and realtimeDecoder counters indicate successful startup with the hints. The realtimeFallback counters record rejected startup attempts. The lowLatencyAdvertised field reports the decoder capability, with -1 for a failed query on API 30 or later. None proves a latency reduction.

The overlay frame-ready callback now shares the camera notification thread. WebView painting stays on the UI thread and texture acquisition stays on the GL thread. Matching 16:9 feeds omit the letterbox test and its two interpolated coordinates. A full-window TV blit skips the extra clear. Other aspect ratios retain their bars. The release build skips diagnostic stage timestamps while preserving presentation timing and both GPU fences.

On Fedora llvmpipe the old and candidate GLES shaders produced identical 1920 × 1080 RGBA images on each corresponding path (direct and shared) for hidden and visible HTML, a transformed camera and both letterbox directions. An initial comparison across different paths showed 147 channels differing by one level in the transformed case. The same-path checks isolate the shader change. No Tegra speedup is established.

At the next authorized switch compare deltas of decodePastTarget (output dequeued after the planned release), lateDecode, previewReadyTimeout, previewReadTimeout, previewSwapOverFrame, previewDropped, missed and overlayRepeats. Inspect scrolling, sound and the independent output. Keep 30 fps, Wi-Fi and the current HDMI mode for the first comparison. Test exact 60 Hz separately off air so a display mode change cannot confound the app comparison.

## Private v26 on the Shield

The installed APK matched the signed build. The package commit through the launch request took 1.98 seconds, excluding the manual pause and broadcast restart. Pairing, the saved camera and the 5 Mbps adaptive ceiling persisted. Both public destinations reported live. HOME reported synchronized announcements and goal. The NVIDIA encoder and decoder both started with the requested scheduling hints and no fallback. Android advertised low-latency decode. These observations establish configuration success only.

The initial sample about six seconds into the session had five missed slots and 40 HTML repeats. During the following 30.1 seconds, 902 program frames included 891 fresh overlay latches and 11 repeats. The sender advanced 900 video and 1,292 audio packets. No more slots were missed during the interval. The target was 4 Mbps.

A later 60.1-second sample at a 4 Mbps target delivered 1,800 video and 2,584 audio packets. Of 1,801 rendered frames, 1,800 used a fresh HTML latch. There were four late decoder releases, four repeated camera frames and one overlay repeat. No additional missed slots, preview drops, GPU wait timeouts, audio overflows or publish retries appeared. These samples cannot isolate the effect of scheduling or measure viewer latency.

## Local video waits after v26

In 30.1 seconds v26 rendered 902 frames with five camera repeats, six outputs available past their target, five late releases and one repeated HTML frame. No new missed slots or publish retries appeared. This sample does not identify the cause of the late frames.

The local candidate wakes the renderer on the first camera notification and leaves subsequent frames on the 30 Hz clock. A normal 33.3 ms deadline fits in one park. Stop unparks the renderer and interrupts the decoder. Decoder input blocks on the frame queue until arrival or shutdown. Video buffer waits use a 50 ms maximum instead of 10 ms. [MediaCodec dequeue](https://developer.android.com/reference/android/media/MediaCodec#dequeueOutputBuffer(android.media.MediaCodec.BufferInfo,%20long)) returns on availability. Neither the 200 ms LAN lead nor the bitrate policy changed.

A Fedora JVM run of 180 frames at 30 Hz measured 360 versus 180 waits on the compiled frame thread. A queue modeling codec output delivered all 180 buffers with 540 versus zero empty timeouts. Frame deadline p95 lateness was 267 versus 291 microseconds, so this shows fewer wakeups without establishing a latency gain. Actual NVIDIA codec and power behavior require hardware testing.

For each output available after its scheduled release, a 64-entry timestamp history identifies the first observed late stage. lateAtInput means the assembled picture reached the video queue after the target. lateAtSubmit means it first crossed the target before codec submission. lateAtOutput includes codec processing and drain-thread scheduling. Absent or duplicate timestamps count as lateUnmatched. These counters cannot distinguish camera capture delay from network delay.

## Local GPU submission after v26

Each Quad now uploads its 64 bytes of fixed geometry once and keeps the two attribute bindings in a context-local GLES 3 vertex array. The TV worker creates its own array. The encoder and TV still share the composed texture and retain their existing synchronization. Sampler units are assigned once and the composition program is selected once per draw.

Release bytecode inspection shows that each draw replaces two attribute pointer calls, two enables and one sampler assignment with one vertex array bind. The HTML composition also removes one redundant program selection. With the HTML pass and both encoder and TV blits, that saves 13 GLES calls per complete frame, or 390 per second at 30 fps. Direct rendering without TV saves five per frame. This counts API calls and excludes initialization.

A Fedora llvmpipe GLES 3 replay compared the v26 client arrays against static vertex arrays with the same 1080p shaders. Each of five inputs (hidden or visible HTML, transformed camera, pillarbox and letterbox) matched byte for byte on the corresponding direct, shared and TV paths. The TV used a second shared context with its own vertex array and a recreated surface mid-run. This does not measure NVIDIA driver time or actual HDMI behavior.

## Local transform and viewport reuse after v26

The GL owner continues to latch fresh camera and HTML images. Each HTML program now compares separate 16-float transform snapshots, uploads only changes and updates visibility only on transitions. A hidden page refreshes its matrix when shown if it changed. The 1080p program viewport is set at initialization and on encoder surface activation. The TV viewport and letterbox decision are recalculated on each window attachment.

On Fedora llvmpipe, a 14-step sequence compared separate reference and cached programs at 1080p. It covered repeated draws, camera cropping, page flips while hidden, visibility transitions, both aspect corrections and TV surface recreation. All 42 corresponding direct, shared and preview images matched byte for byte. The two matrix and visibility uniform calls totaled 84 on the reference path and 12 with caching. At 30 fps with constant transforms, visibility and surfaces, three uniform updates and three viewport calls per frame are avoided with TV and encoder active. Actual change frequency and Tegra performance remain unmeasured.

## Private v27 on the Shield

The signed, non-debuggable replacement matched the installed APK hash. The Android commit command through the launch request took 2.4 seconds, excluding the manual pause and restart. Pairing, the saved camera and the 5 Mbps adaptive ceiling persisted. LG1 confirmed both routes, public discovery reported both providers live and HOME reported synchronized announcements and goal. Both NVIDIA codecs started with the scheduling hints. The first observation, about eight seconds into the session, showed three missed program slots and 42 overlay repeats.

In the next 60.1 seconds the renderer, TV and visible HTML advanced 1,801 frames each. There were 1,789 fresh overlay latches and 12 repeats. The sender advanced 1,804 video and 2,588 audio packets with no retries. No additional missed slots, late decoder releases, preview drops, GPU wait timeouts or audio overflows were recorded. Two delayed acknowledgments reset the recovery timer, leaving the target at 4 Mbps. The operator confirmed normal, smooth camera and HTML on the TV. This checks operation and does not establish a change in end-to-end latency.

## Local relay and pacing work after v27

The v27 live sample covered 100 observations over about 56 seconds. The Shield's queue age was 0 ms at the median, 333 ms at p95 and 388 ms maximum. No new missed slots or publish retries appeared. On LG1 an older zap.stream socket held 8,404,616 unsent bytes with a zero receive window and no send for over two hours. A separate active connection advanced normally. Avoid mixing counters from different connections.

### Provider monitoring and shutdown

Each new upstream socket requests a 15-second Linux TCP_USER_TIMEOUT. The setting is per connection and covers prolonged unacknowledged or zero-window stalls. A failed or unsupported option leaves OS defaults in effect. Shutdown gives each writer half a second to close and aborts a stuck transport. Neither setting retroactively changes existing sockets.

Each provider's active writer is sampled every 250 ms. The queue estimate combines Linux SIOCOUTQNSD with the asyncio write buffer, excluding data already in flight. It cannot establish viewer playback. The relay reports queue_level, unsent_bytes and user_timeout through the private health snapshot and tools/media_network.py. Level 0 means unavailable, 1 means at most 64 KiB, 2 means transient backlog and 3 means at least 256 KiB for a second. Once sustained, backlog must fall to 64 KiB or less to clear. Missing measurements revert to unknown.

Only the private type-4 LG control receipt uses a tagged 24-bit timestamp. The high 20 bits are 0x4c470. Bits 3–2 identify the YouTube level and bits 1–0 the zap.stream level. The 16-byte message size, stream ID, route hints and media timestamps are unchanged. v27 ignores this field. The new app treats an untagged relay as unknown and retains ordinary pacing. The TV displays sustained backlog and the counters include youtubeQueue, zapQueue, youtubeBusyReports, zapBusyReports and recoveryProviderResets. Fresh sustained backlog cancels burst credit and resets bitrate recovery. Existing local downshifts and overflow protection still apply. A single destination cannot force a shared bitrate reduction on its own.

### Keyframe pacing

Two consecutive clear reports from both accepted destinations, no more than two seconds apart, enable saving otherwise discarded idle credit. The latest report must be no older than two seconds. Frames must start within 66 ms of enqueue with no overdue acknowledgment. The additional 32 KiB reserve applies only to keyframe groups and never increases the ordinary initial burst. It reduces subsequent scheduled intervals by at most 20 percent, up to 1.25 times the usual pace. Blocked writes, stale or adverse feedback, excess queue age and long idle gaps discard the reserve. The video ceiling and 200 ms camera lead remain unchanged. pacedKeyframes counts accelerated groups. pacingCreditUs sums scheduled time spent from the reserve, not measured viewer savings.

A Fedora replay used the compiled sender, the existing 1,914 encoder sizes scaled from 3 Mbps, 600 bytes per frame for audio and overhead, modeled keyframes every 60 frames starting at index 20, a 5,980 kbps pacer and a virtual sink. In the candidate run clear feedback was assumed after the first 60 frames. Across each pair the payload CRC32 matched.

| Modeled video | Median keyframe write completion before → after | p95 queue age before → after |
| --- | --- | --- |
| 3 Mbps | 338.4 → 294.6 ms | 244.7 → 206.5 ms |
| 4 Mbps | 464.0 → 420.2 ms | 393.0 → 359.4 ms |
| 5 Mbps | 595.1 → 551.3 ms | 545.8 → 514.0 ms |

The queue model and live snapshots use different sampling and inputs. A loopback receiver that never read timed out in 15.32 seconds. An isolated dual TLS receiver test interrupted the zap mock, which reconnected in a second segment while the YouTube mock continued in one segment. Both decoded without corruption and matched the original compressed payloads. The detector changed from live to unknown during interruption and returned to live on recovery.

These are local changes. At a separately coordinated off-air deployment, update the LG1 relay and the Shield. HOME needs no change. Verify the active upstream queues, timeout setting, new pacing counters, local queue age, retransmissions and both public destinations. Compare at the same bitrate and confirm any reduction in sender delay does not move the backlog to LG1. Keep the playout lead fixed for this comparison.

### Camera interruptions and program health (local candidate)

A 120.777 s read-only v27 sample at a stable 5,000 kb/s target showed
58,917,470 additional video bytes in 3,623 frames (3.903 Mb/s, 30.0 fps).
Publish retries and missed slots did not increase. This measures sender payload.
It cannot distinguish scene complexity, encoder rate control or sender losses.
The candidate displays separate ten-second encoded and sent video payload rates
in TV Settings. These are independently sampled wall-clock windows, so compare
several consecutive readings. Neither measures provider playback. No bitrate
increase or playout buffer change accompanies this measurement.

For an active HTML relay session with a previous picture, loss of RTSP or more
than 500 ms without a new image switches to a labeled hold. The page continues
painting but the whole HTML layer, including payments, stays hidden. Video uses
the existing 30 Hz clock. Missing camera audio leaves a timestamp gap. A fresh
decoded image clears the notice and requests an IDR. Compatible AAC headers
keep the publisher connected and overlapping AAC timestamps are dropped.
A changed AAC configuration resets the transport. The ten-second image limit,
fatal input errors, manual pause and session expiry still take precedence.

A failed page check hides the overlay until a successful check and fresh paint.
Health expires after four seconds and paint after two. A missing or invalid
health result no longer forces a restart before 30 seconds since the last good
check or page open. Browser and paint errors retain their own restart path.

The TV status measures decoded camera audio before local mute. It warns after
two seconds without packets or decoded PCM, five seconds near digital silence
(peak at most 8 in signed 16-bit units), or at least 1% of frames near full
scale (32760 or more in either channel) in a half-second interval. These are
indicators, not proof of camera mute or distortion. No audio warning is encoded.

With the existing local fixture, run the dual-receiver timing regression from
the repository root with the following command.

```sh
PYTHONPATH=tools .private/venv/bin/python -c 'from relay_test import check_camera_gap; check_camera_gap()'
```

Both mock receivers decoded 240 video frames and 86 audio frames each in one
segment per receiver, with matching compressed payloads, a 6,014 ms AAC gap
and a maximum 34 ms video interval. The test keeps fixture video flowing.
It does not simulate Android decoder teardown or verify the rendered picture.

Before relying on the change, test a private Shield feed with a forced short
RTSP break and a separate break longer than ten seconds. Check the notice,
payment suppression, new IDR, A/V sync, manual pause and cutoff independently
at the receiver. Compare low and high motion at fixed 4 and 5 Mb/s and after
an adaptive rate change while tracking both payload counters and queue age.

### v28 relay continuity

The permanent LG1 service advertises a 60-second break in the pinned TLS
handshake after the session challenge. An authenticated opt-in is required.
Timed production trials, uncommitted route trials and legacy clients retain the
original disconnect behavior. No new listener, route, firewall rule, HOME
service or public API is required. A relay restart still ends the publication.

After a planned break or detected socket loss, LG1 keeps the private nginx
publisher and its two existing push connections open. It substitutes a bundled
one-second group of 1080p30 H.264 frames with a labeled slate and in-band
parameter sets. Rebuild the asset locally with tools/make_reconnect_slate.py.
LG1 needs no video encoder. No camera media is replayed and no audio is sent
during the break. The waiting time before detecting a half-open connection can
still produce a viewer freeze. An explicit stop bypasses the slate when delivered.

Only a new authorized publish with validated headers and a first IDR can
take over. LG1 prepends the returning codec parameter sets to that IDR and
shifts both audio and video timestamps together. The slate worker relinquishes
the publisher before live packets resume. Preflight and empty connections do
not extend the deadline. Expiry closes the publisher and clears permission.
HOME continues using the normal dual-provider health checks throughout.

Run the private regression with the existing fixture from the project root.

```sh
PYTHONPATH=tools:tests .private/venv/bin/python -m unittest test_continuity
```

The local TLS mock test exercised unexpected disconnect, recovery, planned
update break, recovery and explicit stop in one session at each receiver.
Independent decoding checked both transitions, strictly increasing timestamps,
audio gaps and frame counts. A separate full-duration test counted 1,801 video
packets per receiver two seconds before expiry. HOME's test detector reported
live then idle after the 60-second cutoff. These checks cannot establish real
YouTube or zap.stream playback behavior, retention of a YouTube broadcast ID,
or the installed Shield's update timing.

### v29 checks

The active camera watchdog checks the monotonic time of the last complete
video access unit during a camera broadcast. Two seconds of silence after
established video closes that RTSP socket. The first retry after camera video
waits 200 ms instead of 800 ms. Decoder teardown, handshake and the next IDR
still take time. The existing startup rules, error limits, labeled hold and
ten-second image cutoff remain in force.

LG1 checks video progress independently every 250 ms while negotiating no
other sender. After two seconds without video on a negotiated connection that
has already forwarded video, it shuts down the stalled socket so the existing
bounded slate path can run. Audio and private counter reports cannot reset
that timer. A normal stop command still closes the publisher. This can cause
a reconnect during a severe upload stall, and must be checked against real
Wi-Fi and large keyframes. It does not eliminate the initial freeze.

The foreground TV activity checks Android display power once per second and
detaches the preview surface when the display is off or Android is no longer
interactive. This reuses the direct encoder path. Manual preview detachment
survives wake. The existing onStop handling already covered Android sleep.
A TV that leaves the Shield display active may still need manual detachment.

The loopback test maintains an open socket and stops video while sending
audio. It checks slate entry before the four-second socket timeout, both
mock provider connections across recovery, decoded frame counts, exclusion
of the private report from recorded FLV, and idle detection after Stop.
Hardware validation is still required for camera recovery, display behavior,
the bitrate controller and actual provider playback.
