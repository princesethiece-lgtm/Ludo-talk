# AN Ludo — Premium Edition

## Run
- Standalone `AN-Ludo-Premium.html` in the outer ZIP includes the game and three.js; open it in a browser that permits local HTML. For iPhone, serve the web folder over HTTPS and use Safari > Add to Home Screen.
- Deploy the complete `ludo-web/` folder to a web server (including its local JS, manifest, icons and service worker). `python3 -m http.server 8080 --directory ludo-web` works for local desktop testing.
- Edit `web/index.html` and run `python3 ludo-web/build.py` to regenerate the web build. The build script copies its runtime dependencies.

## Changes
- Midnight/champagne interface, board inlay, metallic pawn trim, cinematic lighting, responsive portrait/landscape layout, turn status and event banners.
- Premium mode: faster capture animation, subtle star bursts, expanding rings, original synthesized percussion, softer capture and victory sounds. Classic comedy mode retains the animal and dhol-player animations. Toggle in Pause.
- Audio compressor and reduced music gain. Sounds are synthesized, not recordings; original voice-data file is empty.
- Random dice is the default. Optional Assisted six restores the original pity-roll behavior. Removed original hidden triple-tap cheat (biased dice and capture immunity). Core movement rules retained.
- Fixed duplicate animation loop on rapid navigation and included missing runtime dependencies in web deployment.

## Verification
JavaScript syntax check passed. Chromium inline-page smoke test passed for 2D fallback, local two-player setup, forced six/token entry, pause/resume, settings and landscape layout, with no page errors. The test environment could not create a WebGL context or navigate to local files/HTTP; 3D rendering, actual audio listening, iPhone Safari, service-worker offline installation and full match play are not verified. The supplied source archive does not contain the native iOS project described in its original README; no IPA is included.
