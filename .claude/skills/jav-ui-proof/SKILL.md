---
name: jav-ui-proof
description: Any change under ui/ in 58_JAV_AI (CLAUDE.md §9, DESIGN). Use it before and after changing a screen - the owner's design rules, the design skills to use and to avoid, the before/after screenshots, and the owner's approval of a visible change.
---

# A changed screen

Sources: `CLAUDE.md` §9 (the frontend rules) and §2.7 (a visible change is a stop for the owner); `docs/guides/DESIGN.md` (§7 the owner's rules; §2–§5 tokens, type, components and
tables; §6 checking a screen). This skill names the steps; the rules live there.

## Before

- A visible UI change needs the owner's design approval with screenshots; under the autopilot it is a stop, and so is
  a release with one.
- Read DESIGN §7 and the parts the change touches. The confirmed brief and those rules win over any skill's defaults.
- The design skills: `interface-design` builds; audits use `web-design-guidelines` and
  `interface-design:design-review`. Not `frontend-design`, the Taste skills or UI/UX Pro Max. No image generation, and
  no screenshot of a real document leaves the machine.
- Dependencies: React and plain CSS stay; a small headless library or icon set only with the owner's approval,
  self-hosted.

## While changing

- Every colour is a token in `ui/src/styles.css`, for light and dark; burgundy marks only the primary action and the
  brand.
- Source strings are English; the Hungarian comes from the UI translation files and stays the default display
  language.
- `cd ui; npm run build`, `npm test`, `npm run lint` and the translation check, `npm run i18n:check`.

## Proof

- Before/after screenshots of every changed screen in light and dark at 1366×768 and 1440×900, kept in the git-ignored
  `.playwright-mcp/`, and DESIGN §6's checks.
- The UI tests stay green.
- Show the owner the screenshots and ask for approval with the clarification tool before the change goes into
  `main`.
