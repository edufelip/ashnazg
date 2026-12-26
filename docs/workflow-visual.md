# Inspect a mobile journey frame by frame

Use `ashnazg workflow visual --input journey.json` on a private, read-only recording. The command runs offline. It never captures a display, changes settings or contacts a service. Keep the report private because it includes relative file names, control identifiers and sampled colors.

## Reproduce the checkout failure

From the repository root, generate two seven-frame synthetic recordings of a keyboard rising during postcode entry. The good checkout keeps Pay above the keyboard. The broken one leaves Pay behind the keyboard, briefly loses the order summary and misses a frame deadline.

```sh
out=$(mktemp -d)
python3 -B examples/workflows/visual_demo.py "$out/checkout"
python3 -B -m scripts.workflows visual --input "$out/checkout/good.json" --output "$out/good-report.json"
python3 -B -m scripts.workflows visual --input "$out/checkout/broken.json" --output "$out/broken-report.json"
```

The first analysis exits 0. The second exits 1 intentionally. Open `broken-1.png` at 20 ms for the first overlap and `broken-2.png` at 40 ms for the flash. Frame 3 arrived at 72 ms, 12 ms past its deadline. The report also records a sampling gap and withholds contrast where the keyboard obscures the sample.

Omit `--output` to print JSON. A named output must be new. Exit 0 means the requested checks passed on the observed samples. Exit 1 preserves findings even when other checks lack evidence. Exit 2 means inconclusive evidence or a blocked request. Inspect `missing`, `gaps` and `not_requested` before interpreting results. A pass cannot exclude a glitch between samples.

## Supply a recording

Use the [demo generator](../examples/workflows/visual_demo.py) for a complete schema 1 example. A representative frame in the `frames` array looks like this.

```json
{
  "action": "enter-postcode",
  "png": "good-1.png",
  "timestamp_ms": 20,
  "deadline_ms": 20,
  "surface": [5, 5],
  "keyboard": [0, 340, 180, 20],
  "controls": [{
    "id": "pay",
    "role": "text",
    "bounds": [12, 294, 156, 30],
    "stable": false,
    "foreground": [79, 304],
    "background": [74, 304]
  }]
}
```

- Set `schema` to 1. Supply `theme` as `light`, `dark` or `high_contrast`, the intended `cadence_ms`, and at least three same-size frames with strictly increasing timestamps in milliseconds. Choose opaque action and control IDs. Use the same action ID throughout one transition.
- Set `clock` to `presentation` only for app frames already paired with their own display deadlines on the same clock by a trusted observer. Supply each pair as `timestamp_ms` and `deadline_ms`. Use `capture` for screenshot timestamps. Display timing then stays inconclusive even when images arrive regularly. The analyzer does not import Perfetto, verify the source layer, infer dropped frames or validate device settings.
- Use top-left image coordinates in physical pixels. Each rectangle is `[x, y, width, height]`. List controls required to remain visible. Add a parent `clip` rectangle where appropriate. Set `stable` to false for intentional movement. Omit `keyboard` throughout to skip overlap checks, or provide its rectangle on every frame with `null` when hidden.
- Supply exact points on opaque glyph interiors and nearby flat backgrounds. Use the rendered `role` of `text`, `large_text` or `icon`. For dark mode, choose a `surface` point on the expected dark backdrop. Avoid gradients, content imagery and antialiased edges. Native accessibility and human review remain necessary.
- Set `expect_motion` to true only for a continuously moving segment. For a reduced-motion comparison, use `motion` set to `reduced` and a `baseline` array of normal-motion frames with PNG, action and timestamp. Record the same action, theme, viewport, endpoints and intended cadence under independently confirmed settings. Frame counts can differ.

Keep the trusted recording directory immutable during inspection. Input JSON is bounded to 4 MiB. Each sequence permits 512 relative PNG paths beneath the manifest directory. Symlinks and traversal are rejected. Use opaque single-image, noninterlaced 8-bit grayscale or RGB PNGs up to 4096 pixels per side and 16 MiB each. Both sequences share limits of 256 MiB encoded and 256 million pixels.

## Interpret findings

The report binds the manifest and decoded images to SHA-256 digests of the source bytes. Findings point to zero-based frames, actions, timestamps and PNGs. The thresholds below are local review rules.

| Check | Signal |
| --- | --- |
| Jank | Actual presentation after its own deadline. Per-action and overall late rates require complete pairs. |
| Stutter | Unchanged sampled pixels for at least 50 ms during expected motion. Intervals over 1.5 times cadence break the run and count as gaps. |
| Blank or flash | A grid up to 80 × 80 has at most five levels of range per channel, or at least 15% of points change and return in one frame lasting at most 100 ms. A change needs a channel difference of at least 24. |
| Geometry | Any keyboard overlap, overflow beyond the image or clip, or a stable control moving or resizing by at least the larger of 8 px and 5% of the shorter screen side. |
| Color | Linearized sRGB contrast below 4.5 for text or 3 for large text and icons. A dark surface with relative luminance above 0.5 triggers review. |
| Reduced motion | For every sample, weight the smaller changed fraction against either endpoint by time to the next sample. Flag more than half the normal total. Gaps, mismatched actions, endpoint differences above 3% or normal exposure below one fraction-ms prevent a decision. |

Small or short-lived changes can escape the grid. Intentional flashes, uniform loading screens and inaccurate source bounds can cause findings. Review retained images before assigning cause.

## Local evidence

Run `python3 -B -m unittest tests.test_workflow_visual`. On 2026-12-26 the [paired synthetic test](../tests/test_workflow_visual.py) detected the intended class in 10/10 severe journeys and flagged 0/10 clean journeys. Each class had one planted case. The independent 100-frame timing example measured 5/10 late in the scroll and 5/100 overall. The checkout generator also exercised the source CLI. These deterministic fixtures do not estimate Android or iOS sensitivity, false positives or display performance.
