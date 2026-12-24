# Local avatar runtime dependencies

Unmodified browser distributions, fetched 2026-10-27. No external CDN is contacted at runtime.

| Local file | Pinned upstream | SHA-256 |
| --- | --- | --- |
| pixi-6.5.10.min.js | https://unpkg.com/pixi.js@6.5.10/dist/browser/pixi.min.js | 403F2F2EE8145FA17F60C5C89403056EFE2680E5096EC2762036486914ED19C5 |
| pixi-csp-6.5.10.min.js | https://unpkg.com/@pixi/unsafe-eval@6.5.10/dist/browser/unsafe-eval.min.js | 94BB4BFDBD015087772EE03BC4117E253C326E8CA73A61646BD331B22F6847AD |
| pixi-live2d-0.4.0.min.js | https://unpkg.com/pixi-live2d-display@0.4.0/dist/cubism4.min.js | AF1267E6D52759B245766C578D905BFA025B532D5C3CC727C370957C4409E21B |

PixiJS and the display wrapper are MIT licensed. Their complete notices are in the adjacent LICENSE-pixi.txt, LICENSE-pixi-csp.txt and LICENSE-pixi-live2d.txt.

The display distribution also contains Live2D Cubism Framework code, which has its own terms; see LICENSE-live2d-framework.md and https://github.com/Live2D/CubismWebFramework. Its licensing is not replaced by the wrapper's MIT license.

**Live2D Cubism Core is NOT bundled.** Obtain it from the official SDK under the applicable proprietary terms. Only an explicitly installed local Core script can be loaded. The model picker cannot import executable code. This viewer currently targets Cubism 3/4 features; do not infer full Cubism 5 support.
