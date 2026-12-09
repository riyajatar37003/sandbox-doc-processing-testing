# Scanned SynthDocBench: approach

Goal: noisy "scanned" copies of the 200 clean SynthDocBench PDFs (10,162 pages), to test QnA accuracy under scan and camera noise. Originals are untouched.

## Sets

| Folder | What it is |
|---|---|
| `SynthDocBench_scanned/` | **Main set.** 200 PDFs, one noise type and one level per page, balanced. |
| `SynthDocBench_scanned_stacked/` | 200 PDFs, several mild degradations stacked on every page (Genalog/Nougat style). |
| `SynthDocBench_multicapture/` | 20 documents, each page "captured" 4 times under different setups (WildDoc style), for a Consistency Score. |

Multi-capture setups (our mapping of WildDoc's factors): A bright and frontal (mild skew + mild blur), B dim and angled (mild low light + moderate perspective + mild noise), C shadowed and creased (moderate shadow + mild crease + mild skew), D overexposed and blurred (moderate overexposure + moderate blur + mild perspective). The subset is 20 documents (9 domains, dark and light).

Each folder has the same sub-folders and file names as `SynthDocBench/` and a `noise_manifest.json` with the noise applied to every page.

## Main set protocol (RobustVisRAG / OHRBench style)
- Every page gets exactly one noise type at one of 3 levels (mild, moderate, severe).
- 16 types x 3 levels = 48 combinations, dealt out evenly (211-212 pages each, fixed seed).
- Types: gaussian noise, gaussian blur, salt and pepper, ink thickening, ink thinning, JPEG compression, black-and-white (bitmap), bleed-through, low resolution, shadow, low light, overexposure, skew, perspective, crease/wrinkle, bend (grid warp).
- Sources of the operations: Nougat (noise, blur, erosion/dilation, bitmap, JPEG, grid distortion, rotation, brightness), Genalog (salt, pepper, bleed-through), WildDoc (shadow, low light, overexposure, angle, crease, bend).
- Pages are saved as images only (no text layer), JPEG quality 92; JPEG-compression and bitmap pages are saved differently.

## Dark and light pages
92 of the 200 source PDFs are dark-themed (light text on dark background), 108 are light. The page background is detected per page and 8 types adapt to it (ink thickening/thinning swap direction, bleed-through and creases become lighter on dark pages, shadow adds a haze, empty corners use the page colour). Bitmap thresholds are mirrored and overexposure offsets differ so severity is comparable on both. The manifest records `page_polarity` and the exact `value` used per page.

## Checks done
- 200 PDFs, same names and page counts as the originals, no text layer, 48 combinations balanced.
- Contact sheets of real output pages (dark and light, every type and level) reviewed by eye.
- Text-survival measurement on 60 pages (found and fixed two severity problems).
- OCR validation (tesseract, 943 pages, word-F1 against the original text layer, clean baseline 0.968): all 16 types get harder from mild to severe.

## Limits
- Severity values are our own; the papers do not publish all of them. Not calibrated against real scans.
- Operations are OpenCV re-implementations, so numbers are not directly comparable with the papers.
- Synthetic only: no real print-and-photograph subset, and no OHRBench-style formatting noise (text markup).
- One PDF can contain several noise types, since noise is assigned per page.
- Skew, perspective and bend were checked by eye, not numerically.
- Dark-page handling is our own addition; the literature does not cover it.

## Using it
Report accuracy per noise type and level against the clean PDFs. For the multi-capture set, a question counts as correct only if it is answered correctly on all 4 captures.

## Literature
Nougat (arXiv 2308.13418), Genalog (arXiv 2108.02899), Kanungo et al. degradation model validation, OHRBench (arXiv 2412.02592), RobustVisRAG (arXiv 2602.22013), WildDoc (arXiv 2505.11015).
