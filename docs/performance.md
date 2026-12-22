# Deferred performance work

The operator selected the native 1920×1080 camera track and a 1920×1080 program. Keep that configuration as the everyday starting point. It removes the resize pass. Encoding the composite once is still necessary because the HTML graphics change the pixels. The TV, private verification and both eventual provider routes should use that same composition.

The next priority is the clean camera view and a usable broadcaster. Do the following only when returning to performance tuning.

1. Compare camera track 12 at native 1080p against track 13 at 720p with the same HTML, output, frame rate, audio and network. Upscaling 720p would preserve the selected program size but cannot recreate missing camera detail. Report legibility, detail, power if metered, latency and resource cost. A 720p output comparison would be a separate experiment and would require an explicit change to the 1080p target.
2. Separate input gaps, delayed GPU work, compositor latches, socket blocking and receiver arrival using the same time bases as G1. Compare the earlier 720p TV buffer separately. It never changed what was sent.
3. Preserve Wi-Fi for these tests as requested. Note weather, camera connection type, scene motion, daylight and radio conditions for each run. Outdoor weather and wireless conditions are plausible contributors. The current measurements cannot assign causality.
4. Compare longer intervals against the reported memory plateau and Wi-Fi timing. Preserve the failed thresholds and full receiver records. Avoid changing camera, access point, firewall or Android system settings as part of app tuning.
