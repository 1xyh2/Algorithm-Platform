---
status: accepted
---

# Adopt Tailwind CSS v4, Motion, and Apple Design UI Primitives Across the Web Frontend

We are migrating all 36 Next.js frontend routes (72 components) from 9 hand-written CSS files to **Tailwind CSS v4**, **`motion`** (for interruptible spring and gesture interactions), and **`lucide-react`** (thin-stroke iconography) under the Apple Design language, branded as **Luogu Father** with simplified Chinese UI copy and a strict "no decorative small-print explanatory copy" rule.

## Considered Options

- **Keep hand-written semantic CSS + add `motion`**: Lower upfront migration cost, but harder to enforce consistent Apple spacing, translucency, light/dark tokens, and rapid component reuse across 36 routes.
- **Full big-bang rewrite of all 36 routes at once**: Too large for a single verification cycle and risks breaking 27 Playwright E2E suites simultaneously.
- **Tailwind CSS v4 + `motion` + `lucide-react` via expand–contract (chosen)**: Establish a reusable `components/ui/` benchmark layer on `/login`, `/dashboard`, and the shared 4-role `AppShell` first, let Tailwind v4 coexist with legacy CSS during batch migration, and delete the legacy stylesheets once all 36 routes are migrated.

## Consequences

- Frontend styling introduces Tailwind CSS v4 (`@tailwindcss/postcss`), `motion`, and `lucide-react`, with light translucent glass as default, dark mode support, and `prefers-reduced-motion` / `prefers-reduced-transparency` / `prefers-contrast` fallbacks.
- All UI chrome, navigation, and actions use canonical Chinese labels from `GLOSSARY.md`, while preserving natural OI/algorithm tokens (`Luogu Father`, `OI`, `AC`/`WA`/`TLE`/`MLE`/`RE`/`CE`/`OLE`/`PE`/`SE`, `C++`/`Python`, `ICPC`/`IOI`, problem codes) and backend API contracts.
- Existing `data-testid` hooks remain stable; Playwright E2E specs migrate alongside each route batch.
- A static frontend UI linter (`lint:ui`) enforces the zero-clutter "no small-print helper copy" standard (and guards migrated routes against regressions).
