# Lightning Goats Vision on Shield and HOME

Proposed implementation plan · 23 December 2026 · Vision stays off by default

**First decision to earn:** Can the Shield find goats five times per second while the camera, HTML ticker and single 1080p30 encoder keep their timing? Start with anonymous boxes in a private replay. Recognizing a particular goat is a separate test.

## Where the work runs

| Component | Responsibility |
|---|---|
| Shield GPU | Sample the existing camera texture, crop, resize, normalize, run the compact detector, extract identity features if beneficial and draw approved tags. |
| Shield CPU | Schedule work, associate detections with tracks, score identities, enforce expiry and protect the broadcast. |
| HOME | Host private reviews, curate examples, run larger offline models, fit and evaluate classifiers, package approved models and keep rollback copies. Benchmark its integrated GPU if local detection misses the target. |
| LG1 | Keep forwarding one encoded program to both destinations. No vision service or additional encode. |

The goal is daily operation with the Dell off. The existing HOME overlay, media passage and Nostr services remain in place. A failure of the new vision components must leave the existing broadcast path usable.

Read-only checks found Android API 30, OpenGL ES 3.2 and advertised Vulkan 1.1 compute on the Shield. HOME has an Intel i7-14700 and UHD 770 with a Linux render device. These observations establish candidates for testing. They do not establish sustained GPU capacity, app access to CUDA, or a working inference runtime. The [vision runbook](https://github.com/lightning-goats/lightning-goats-vision/blob/main/M6.md) records private replay work and no approved live identity model.

## Frame path

```mermaid
flowchart LR
    Camera --> Decoder[One Shield decoder]
    Decoder --> T[Camera texture]
    T --> C[30 Hz compositor]
    HTML --> C
    C --> TV[Local preview]
    C --> E[One AVC encoder]
    E --> P[HOME passage] --> LG1
    T --> S[GPU resize at up to 5 Hz]
    S --> D[GPU detector]
    D --> I[Track and identify]
    I --> G[Check program and freshness]
    G -. eligible tags only .-> C
    H[HOME model library] -. approved offline update .-> D
    H -. identity profiles .-> I
```

### 1. Prove the GPU path off air

- Finish and verify the 5 Mbps station upgrade separately. Build an isolated benchmark with no provider credentials or publishing functionality. Use the same recorded sequence, moving HTML fixture, audio, preview settings and two private receivers for every comparison. Begin with a synthetic clip. Use authorized private recordings for accuracy.
- In [Program.kt](../app/src/main/java/org/lightninggoats/shield/Program.kt), sample a **new** camera frame after `updateTexImage()` and before `scene.draw()`. Record the source timestamp, transform, frame ID and camera generation. Leave the decoder and original texture ownership on the existing thread.
- Every 200 ms at most, draw into a free, preallocated small texture. Start at 320×320 with aspect-preserving padding. Compare 416×416 and a feeder-region crop if distant goats are missed. Keep regular full-view checks for arrivals. Pass a fence to a worker, allow one inference in flight and replace only a pending sample. Skip work if no buffer is free. Never wait for inference, perform a full-frame CPU readback or add another RTSP connection.
- Run a small, licensed detector with **[ncnn Vulkan](https://github.com/Tencent/ncnn/wiki/FAQ-ncnn-vulkan)** first. Compare the same weights with [LiteRT GPU](https://ai.google.dev/edge/litert/performance/gpu) if conversion is faithful. Use CPU output as the correctness reference. Test FP32 and supported FP16 paths. Include INT8 only if measured end-to-end gains justify it. Record actual GPU layers, CPU fallbacks and transfer costs.
- Start with a measured small asynchronous transfer. Probe shared Android hardware buffers and fences for GLES/Vulkan interop before claiming zero-copy. Keep compute in a separate worker process for native crash isolation. Test worker death and buffer reclamation. Reject any path that can stall the renderer.
- Compare vision off, resize only, detector and full tracking in matched 10-minute runs. Record cold start, warm p50/p95/p99 timings, GPU fence delays, memory, thermal state, skipped samples, HTML repeats, render misses, encode gaps, audio continuity and both receiver results. Repeat the baseline after load. Use GPU timers where supported.

**Proposed first pass criteria.** Aim for 5 samples/s and p95 sample-to-result under 180 ms. Require steady 30 Hz video and HTML scheduling, no new encoder restarts, audio gaps, corrupt packets or queue overflows. Allow at most 0.1 percentage point additional missed render slots and 1 percentage point additional HTML repeats versus the matched baseline. Investigate any new gap over 100 ms. Confirm both private receivers decode the same media. Repeat with TV off and after wake. These targets are provisional.

### 2. Prepare HOME and validate recognition in parallel

1. In [lightning-goats-vision](https://github.com/lightning-goats/lightning-goats-vision), add a HOME profile for offline review and model preparation. Preserve the Dell and OBS guards. Keep the dashboard on loopback, use a separate unprivileged account, cap CPU, memory and storage, and pause bulk jobs when station health degrades. Keep signer and broadcast credentials inaccessible.
2. With approved data, copy a verified snapshot of reviewed examples and annotations. Test restore and compare review counts before switching the dashboard. Keep imagery, embeddings, labels and private weights out of Git and public APKs. Default to no live recording. Set retention and deletion rules before collecting more samples.
3. Split by encounter and day before extraction. Include no-goat scenes, lookalikes, crossings, partial views, changing light, rain and goats without approved names. Use the [existing detector](https://github.com/lightning-goats/lightning-goats-vision/blob/main/M2.md) as an offline comparison. Human review determines ground truth. Compare compact detector recall on full views and crops.
4. Reproduce the [identity scoring and rejection rules](https://github.com/lightning-goats/lightning-goats-vision/blob/main/M3.md) on saved crops. Compare Shield outputs against HOME on identical inputs. Extract detail from native-resolution regions before resizing. Recheck uncertain tracks and crossings. Withhold a name on weak evidence, a narrow lead, conflicting tracks or lost visibility.
5. Report per-goat precision, coverage, identity switches, wrong-name duration and independent encounter counts. Proposed eligibility starts at 99% precision with a 95% lower confidence bound of at least 95% on independent held-out named encounters per goat. Report abstentions separately. Insufficient evidence leaves that goat unnamed. Freeze thresholds before final evaluation and retain any stricter project rules.

### 3. Add the Shield guard and private display

- Implement a Shield-specific equivalent of the [M5 contract](https://github.com/lightning-goats/lightning-goats-vision/blob/main/M5.md). Bind each result to the approved camera profile, crop, mirror, output geometry, model version, source frame and generation. Reject simulated input on the real path. Validate complete snapshots, increasing sequences, unique names and IDs and at most five normalized camera boxes. Undo model padding and apply the actual camera transform exactly once.
- Measure capture-to-display timing with reference motion. Tie frame age to the original source time with a monotonic deadline. Withhold on uncertain time mapping. Start with a 650 ms maximum age, respecting stricter upstream limits and the 850 ms M5 ceiling. Never renew from repeated frames or predictions. Clear evidence on a gap above 300 ms, freeze, empty result, reconnect, pause, scene change or worker failure. Start a fresh generation on discontinuity.
- Interpolate eligible positions on 30 Hz ticks. First draw only on the TV preview and verify absence on **both encoded outputs**. For private encoded trials extend [HtmlScene.kt](../app/src/main/java/org/lightninggoats/shield/HtmlScene.kt) with tags between camera and HTML. Survey both QR codes, ticker and dynamic content. Skip a tag if no collision-free position exists or geometry is unknown.
- Provide a persistent **Vision off** control that clears labels immediately and stops sampling without stopping the stream. Test loss of HOME vision, slow results, stale packets, bad models, crashes and thermal pressure. Shed inference first, then disable vision if broadcast timing degrades. Never lower the stream resolution, bitrate or HTML rate to compensate.

### 4. Choose the deployment from measurements

| Result | Next action |
|---|---|
| Shield meets timing and accuracy | Keep live detection and recognition local. HOME supplies reviewed, versioned model updates between sessions. |
| Detection is fast but identity scoring is weak | Keep names hidden. Improve the data and model on HOME. Test selective classification of small crops on HOME only if it improves held-out results. |
| Shield GPU contention persists | Test reduced work per sample, then benchmark [OpenVINO on HOME](https://docs.openvino.ai/2025/openvino-workflow/running-inference/inference-devices-and-modes/gpu-device.html) against HOME CPU. Use an authenticated encrypted private link for approved downsized samples. Include transfer time in the same deadline. Drop late replies. |
| Neither path passes | Ship streaming with vision disabled. Continue offline review without a new camera feed. |

Run with names withheld for at least one sustained hour and a busy feeding period across two days. Compare matched broadcast counters, inspect alignment during crossings and verify private receiver playback. Rehearse an entire daylight run with the Dell off, test a reboot and restore the previous model. Preserve the existing stop and rollback procedures until all required review jobs have moved.

**Release decision.** Record app and vision commits, model and configuration hashes, dataset revision, approved goats, hardware results, evidence links, exceptions and rollback version. Require explicit operator approval of the Shield guard, geometry and public names before enabling them. Keep the first public activation supervised. A failed check returns to camera plus HTML alone.
