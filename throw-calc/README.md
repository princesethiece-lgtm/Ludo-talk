# AN Throw Calculator

Projector throw-distance calculator (default: ViewSonic PX704HD) with a built-in model search.

- `index.html`, `sw.js`, `manifest.webmanifest`, icons: the web app (installable on the iPhone Home Screen).
- `server.py`: tiny Python server that serves the app and `/api/search?q=<model>`. The search asks AN Search
  (SearXNG on the NAS), opens the top spec pages and reads throw ratio, offset / lens shift, zoom, resolution and lumens.
- Runs on the NAS as the `an-throw` Container Manager project (port 8892), fetched from GitHub at the commit in `ref.txt`.

Specs for PX704HD come from the ViewSonic datasheet (throw 1.48-1.62:1, offset 132% +-10%).
