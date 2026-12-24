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
