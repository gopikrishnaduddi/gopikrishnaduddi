# GopiVerse: test and validation report

Rendered and tested on 7 December 2026 in a Linux build sandbox, before anything was
pushed to GitHub. **Result: 62/62 automated renderer checks and 5/5 browser checks pass.**
Read the limitations section too: some things could not be tested from this
environment, and they are listed there rather than reported as passing.

## Environment

| Tool | Version |
| --- | --- |
| Python | 3.13 (development) and **3.12.3** (the workflow's version) |
| fontTools / Pillow | 4.69.1 / 13.0.0 as pinned in `requirements.txt` (Python 3.12 run); 4.67.0 / 13.0.0 (3.13 run) |
| Headless browser | Google Chrome for Testing 158.0.8127.88 via Playwright 1.63 |
| XML parser | lxml 6.1.3 (strict, no network, no entity resolution) |
| Workflow linter | actionlint 1.7.12 |

## What the build environment could and could not reach

`api.github.com` refused requests from this session ("sessions are bound to their
configured repositories"), and `github.com` profile pages and
`avatars.githubusercontent.com` were blocked. Therefore:

* The **shipped cards** were rendered with no token: data cards carry *SAMPLE DATA*
  or *DATA UNAVAILABLE* labels, the header shows "—" for counters, and the avatar is a
  "GK" placeholder. The first workflow run on GitHub replaces them with live cards.
* The **live code path** (GraphQL queries, pagination, achievements parsing, avatar
  tiles, project stack detection) was exercised with **synthetic fixtures** in place
  of the HTTP layer (`Http.request`). The fixtures mimic GitHub's response shapes but
  contain invented numbers. Screenshots of that run are in
  `docs/previews/fixture-live-mode/` and must not be read as real statistics.

## Requirement checklist (section 21 of the brief)

| # | Check | Result | How |
| --- | --- | --- | --- |
| 1 | Run the renderer | Pass | Offline, no-token, live-fixture, failure and STATIC runs all exit 0 |
| 2 | Generate every SVG | Pass | 23 files (14 cards; creative, projects and contacts are 4 files each) |
| 3 | Validate XML | Pass | lxml strict parse of shipped, live-fixture, STATIC and failure outputs |
| 4 | Verify embedded font subsets | Pass | Each `@font-face` decoded; its cmap equals exactly the characters that face renders in that SVG |
| 5 | Missing or invalid glyphs | Pass | `MISSING_GLYPHS` empty in all runs; dynamic text passes through `clean_text()` |
| 6 | Text boundaries and typography | Pass | Chrome layout: every text run inside its card; no overlapping runs (still composition) |
| 7 | Icon and card overlap | Pass | Analytic sweep of all 36 orbit spheres over 960 time steps: foreground spheres keep 13.5 px or more apart; labels never cross ring titles (x 370 or more vs 334) or the footnote (964 vs 976); rings never collide (35 px gaps). Back/front crossings are deliberate depth occlusion |
| 8 | README image paths | Pass | All 23 relative paths exist; each card referenced once |
| 9 | Project and social links | **Partly** | All 8 links present and wired (rendered page shows 9 linked images incl. badge). Fetching them was blocked here; the LinkedIn profile was confirmed through a search index result. See limitations |
| 10 | Headless browser render | Pass | Every card loaded through `<img>` (GitHub's sandbox model) and directly |
| 11 | Animation stage screenshots | Pass | `docs/previews/stages/` (25 frames, exact times via `setCurrentTime`) |
| 12 | Desktop and narrow layouts | Pass | README rendered with a CommonMark+HTML parser at 878 px and 390 px: no horizontal overflow, pairs stay 2 per row and contacts 4 per row, uniform 16 px row gaps. `docs/previews/readme-*.png` |
| 13 | `STATIC=1` | Pass | No SMIL, keyframes, `animation:` or motion layer in any file |
| 14 | Reduced motion | Pass | Chrome with a real reduced-motion preference: cards in `<img>` do not move between 0.7 s and 2.6 s, and match the `STATIC=1` render pixel for pixel. The still compositions contain no SMIL |
| 15 | Missing token and API failures | Pass | no-token, HTTP 502, GraphQL `errors` payload, achievements HTTP 503: all exit 0 with labelled fallbacks; write guard keeps existing live cards |
| 16 | No JavaScript | Pass | No `<script>`, `on*=` handlers or `javascript:` |
| 17 | No external dependencies | Pass | Every `href`/`src`/`url()` is `#id` or `data:`; no `http(s)` in markup outside `<title>`/`<desc>` text |
| 18 | Workflow YAML | Pass | PyYAML parse + actionlint 1.7.12, no findings (shellcheck not installed, so run-script linting is limited) |
| 19 | Deterministic output | Pass | Two runs from the same snapshot: 23/23 byte-identical. Two offline runs: identical |
| 20 | Fix defects | Done | See the list below |

## Functional checks with synthetic fixtures

* Stars summed over two paginated repository pages, including forks (32 = 21+2+5+4).
* Fork languages excluded; a repository with more than 20 languages triggers nested
  language pagination, and its extra bytes are merged.
* All contribution years (2021-2026) merged. Longest streak 41 days
  (2024-04-02 to 2024-05-12); current streak ends today; busiest day detected.
* 53×7 Sunday-first grid whose last filled cell is today; 52 weekly sums; 60-day window.
* Achievements HTML: names and x2/x3 tiers parsed, a duplicate badge merged,
  unrelated HTML yields nothing (so the card shows "unavailable" instead of guessing).
* GopiSelect stack detected from `package.json`, topics and languages; Public chip
  and language pill appear only when the repository metadata says so.
* Rank: all targets give S/100 and zero activity gives B/0. Trophy tiers switch
  exactly at their thresholds.
* The test token never appears in any SVG or log; it is sent only as an
  `Authorization` header.

## Defects found and fixed during QA

1. Fragment Mono's coding ligatures pulled 11 extra glyphs into subsets. Layout
   features are now limited to kerning, so drawn glyphs match the hmtx measurement.
2. Fragment Mono builds `>` from a `<` component, which left an unrequested `<`
   in the cmap. Component-only glyphs now lose their cmap entry, so subsets map
   exactly the characters each card uses.
3. README spacing differed between lone `<img>` lines (raw HTML blocks, no margin)
   and Markdown-link rows (paragraphs). Image rows are now wrapped in `<p>`,
   giving uniform 16 px gaps.
4. Project descriptions overlapped the illustrations. Illustrations moved right,
   the text wash is stronger, and descriptions are kept to two lines.
5. Stats card: the footnote collided with bar labels and the threshold line touched
   the edge. The floor was raised and the coin and labels re-spaced.
6. The activity ribbon's translucent front face let hidden roof faces show through;
   it is now opaque.
7. The header and Tetris SVGs were trimmed (shared `<use>` tiles and cells,
   integer offsets): from 389 KB and 259 KB to 355 KB and 196 KB.
8. The empty achievements state used heavy dashed fills; it now uses light outlines.
9. Test-harness fixes (not renderer bugs): a fixture value collision and the token
   scope in one test.

## Card sizes (shipped build)

| Card | KB | Card | KB |
| --- | --- | --- | --- |
| 01-header | 354.8 | 11-creative ×4 | 25.6–26.1 |
| 02-about | 44.7 | 12-project ×4 | 23.4–39.1 |
| 03-tech-stack | 246.7 | 13-connect ×4 | 9.0–10.0 |
| 04-stats | 36.8 | 14-footer | 20.5 |
| 05-languages | 33.2 | 06-streak | 23.2 |
| 07-contribution-tetris | 195.6 | 08-recent-activity | 56.3 |
| 09-trophies | 64.0 | 10-achievements | 15.8 |

## Limitations (not tested, or tested only indirectly)

* **Real GitHub API and pages.** Not reachable from the build environment. The
  GraphQL queries were tested against fixtures with GitHub's response shapes, not
  against GitHub. The achievements parser was tested against markup modelled on
  GitHub's achievements tab (`alt="Achievement: …"` plus `achievement-tier-label`).
  If GitHub changes that markup, the card falls back to "Achievements unavailable"
  rather than showing anything invented.
* **The built-in `GITHUB_TOKEN`'s access to `contributionsCollection`** is expected
  but could not be confirmed here. If the first run logs
  `Resource not accessible by integration`, add the optional `PROFILE_TOKEN`
  (docs/SETUP.md).
* **Rendering on github.com** (raw image serving, GitHub's sanitiser) was approximated
  with a local CommonMark+HTML render and `<img>` loading in Chrome. Check the
  profile page after the first run.
* **Browsers:** only Chrome was available. CSS keyframes, SMIL, `data:` fonts and
  `prefers-reduced-motion` are supported in current Firefox and Safari, but they
  were not tested here.
* **Links:** the Vercel demos, the GitHub profile and the portfolio could not be
  fetched from this environment. Open each card's link once after publishing.
* **Komarev badge:** komarev.com was unreachable here, so the badge image did not
  load in the local render; its URL uses the documented `color`, `style` and
  `label` parameters.
* **Workflow execution:** linted, not executed. Action SHAs were taken from
  `git ls-remote` (checkout v7.0.1, setup-python v7.1.0).
