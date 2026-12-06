# GopiVerse profile: setup and maintenance

This repository is a GitHub **profile README**. Everything you see on
`github.com/gopikrishnaduddi` is the `README.md` file plus the SVG cards in
`profile/cards/`, which `profile/render.py` regenerates every day.

```
README.md                         profile page layout (HTML + Markdown, GitHub-compatible)
requirements.txt                  fonttools + pillow, pinned
.gitignore
.github/workflows/profile-cards.yml  daily render + commit
profile/
  render.py                       the renderer (data, components, cards, output)
  config.json                     all text, projects, stack, links, thresholds
  icons.json                      Simple Icons path data + licence/attribution
  ICONS-LICENSE-CC0.md            Simple Icons collection licence
  fonts/                          Bricolage Grotesque + Fragment Mono (WOFF) and their OFL licences
  cards/                          generated SVGs (do not edit by hand)
docs/
  SETUP.md                        this file
  TEST_REPORT.md                  what was tested and how
  CREDITS.md                      fonts, icons, trademarks
  previews/                       screenshots
```

## 1. First-time setup

1. **Push the files** to the special profile repository
   `gopikrishnaduddi/gopikrishnaduddi` (its name must equal your username, and it
   must be public). If the repository already has a README you want to keep, merge
   by hand instead of overwriting it.

   ```bash
   unzip gopiverse-github-profile.zip -d gopikrishnaduddi
   cd gopikrishnaduddi
   git init -b main
   git add .
   git commit -m "GopiVerse profile"
   git remote add origin https://github.com/gopikrishnaduddi/gopikrishnaduddi.git
   git push -u origin main
   ```

   (If the repository already exists with history, clone it and copy these files in
   instead of `git init`.)

2. **Allow the workflow to push.** The workflow requests `contents: write`. If your
   account or organisation restricts this, open *Settings, Actions, General,
   Workflow permissions* and choose *Read and write permissions*.

3. **Run it once.** The push in step 1 already triggers the workflow, because it
   changes `profile/**`. You can also open *Actions, Profile cards, Run workflow*.
   After about a minute the bot commits fresh cards with your real numbers, avatar
   and achievements, and the "SAMPLE DATA" labels disappear.

The cards shipped in the ZIP were rendered **without a GitHub token** (the build
environment had no access to the GitHub API), so data cards carry a visible
*SAMPLE DATA* or *DATA UNAVAILABLE* label and the avatar is a "GK" placeholder.
Nothing in them is presented as a real statistic.

## 2. Tokens

The workflow passes `secrets.PROFILE_TOKEN || secrets.GITHUB_TOKEN` to the
renderer as `GITHUB_TOKEN`. The token is only sent in the `Authorization` header
to `api.github.com/graphql`; it is never printed, written to a card or committed.

* **Default:** the built-in `GITHUB_TOKEN` reads public profile data, which is
  everything the cards need.
* **Optional `PROFILE_TOKEN`:** add one only if the run log shows
  `GraphQL error: Resource not accessible by integration`, or if you want
  repositories that only you can see counted in the language chart. Create a
  classic personal access token with the `read:user` scope (add `repo` only if you
  want private repositories' languages), then add it under *Settings, Secrets and
  variables, Actions* as `PROFILE_TOKEN`. Private contributions appear in the
  calendar when *Include private contributions on my profile* is switched on in
  your GitHub profile settings.

## 3. Everyday maintenance

Edit `profile/config.json`, not the SVGs. Pushing a change to `profile/**`
re-renders the cards automatically.

| To change | Edit in `config.json` |
| --- | --- |
| Name, tagline, roles, info rows, orbit logos | `profile` |
| Chat questions and answers | `chat.messages` |
| The 36 stack tools and their rings | `stack` (keys must exist in `icons.json`) |
| Creative engineering cards | `creative` |
| Projects (text, links, tech, colours) | `projects` |
| Contact buttons | `contacts` |
| Footer text | `footer` |
| Language chart grouping/exclusions | `languages` |
| Activity rank weights and grade thresholds | `rank` |
| Trophy thresholds | `trophies` |

Adding a technology: copy its entry from the `simple-icons` package
(`icons/<slug>.svg` path data and `_data`/`data/simple-icons.json` hex) into
`icons.json` under `icons`. If Simple Icons has no logo for it, add a text entry
under `monograms`; the card then shows a labelled text mark instead of an invented
logo.

### Rendering locally

```bash
python -m pip install -r requirements.txt
GITHUB_TOKEN=ghp_your_token python profile/render.py     # live data
python profile/render.py                                  # no token: sample/unavailable states
STATIC=1 python profile/render.py                         # final frames, no animation
GOPIVERSE_CARDS_DIR=/tmp/cards python profile/render.py   # write somewhere else
```

Other switches: `GOPIVERSE_OFFLINE=1` skips the network;
`GOPIVERSE_SAVE_SNAPSHOT=file.json` saves the fetched inputs and
`GOPIVERSE_SNAPSHOT=file.json` renders from them. That is useful for debugging
layouts. Snapshots contain API data and are git-ignored; never commit them.

## 4. How the data is defined

| Card | Value | Period / source |
| --- | --- | --- |
| Header | Followers, public repositories, stars received | current totals |
| Header | Contributions | GitHub's rolling 12-month calendar |
| Header ring | 52 bars | weekly sums of the last 52 weeks |
| Stats | Commits | commit contributions, last 12 months |
| Stats | Pull requests, issues | all time |
| Stats | Stars | sum over every repository you own |
| Stats | Contributed to | GitHub's `repositoriesContributedTo` (past year) |
| Languages | Share of bytes | owned, non-fork repositories visible to the token |
| Streak | Total | sum of every contribution year since joining |
| Streak | Current | consecutive days with 1+ contribution ending today, or yesterday if today has none yet |
| Streak | Longest | longest run in the full history |
| Tetris | Calendar | last 53 weeks, Sunday-first like GitHub |
| Tetris | Heat colours | level 0 = no contributions; levels 1-5 = quintiles of your active days |
| Activity | Ribbon | daily contributions, last 60 days |
| Trophies | Commits | all-time commit contributions |
| Trophies | Years | full years since the account was created |
| Achievements | Badges and tiers | parsed from `github.com/<user>?tab=achievements` |

**Custom activity rank.** Not an official GitHub rank.
`score = 100 × Σ weight × min(1, ln(1 + value) / ln(1 + target))` over commits
(0.30, target 1000), pull requests (0.20, 100), issues (0.10, 50), stars
(0.20, 200), repositories contributed to (0.10, 25) and followers (0.10, 100).
Grades: S 85+, A+ 70+, A 55+, A- 40+, B+ 25+, otherwise B.

**Custom trophies.** Not official GitHub awards. A tier is earned at or above its
threshold:

| Trophy | Bronze | Silver | Gold |
| --- | --- | --- | --- |
| Commits (all time) | 100 | 500 | 1,000 |
| Stars | 10 | 50 | 200 |
| Pull requests | 10 | 50 | 200 |
| Public repositories | 10 | 25 | 50 |
| Followers | 10 | 50 | 200 |
| Issues | 5 | 25 | 100 |
| Years on GitHub | 1 | 3 | 5 |

## 5. What happens when GitHub is unavailable

* No token, or the API fails: data cards render clearly labelled sample values,
  and the header shows "—" instead of counters.
* **But** a card that already holds live data is never replaced by such a
  fallback: the renderer reads the `data: live` marker in the existing SVG and
  keeps it. So a bad day never overwrites good cards with sample numbers.
* Achievements that cannot be read show a quiet "Achievements unavailable" state.
  No achievement is ever guessed.
* The workflow commits only `profile/cards/`, only when something changed, with
  `[skip ci]`. Its own push cannot re-trigger it, because pushes made with
  `GITHUB_TOKEN` start no workflows and card-only changes are excluded by the
  path filter.

## 6. Updating fonts or icons

Fonts come from the official npm packages and are stored locally, so the daily
run never needs npm:

```bash
npm pack @fontsource/bricolage-grotesque @fontsource/fragment-mono
# copy files/*-{latin,latin-ext}-{500,700,800}-normal.woff (Bricolage) and
# files/*-{latin,latin-ext}-400-normal.woff (Fragment Mono) into profile/fonts/,
# and keep each package's LICENSE as OFL.txt
```

Icons come from `npm pack simple-icons`. Copy the path data (24×24 viewBox),
`hex`, `source`, `license` and `guidelines` into `icons.json`.

## 7. Animation notes

* Everything is CSS keyframes or SMIL. No SVG contains JavaScript or loads
  anything external; fonts are subset per card and embedded as base64 WOFF.
* Each animated card holds two compositions. When the viewer's system asks for
  reduced motion, a `prefers-reduced-motion` media query hides the animated one
  and shows a static final frame that contains no SMIL at all.
* Chrome pauses SVG image animations while the image is off screen, so cards further
  down the page start their entrance animation when they are scrolled into view.
* GitHub shows SVGs through `<img>`, which does not support links inside the
  SVG. That is why the README wraps project and contact cards in Markdown links.
