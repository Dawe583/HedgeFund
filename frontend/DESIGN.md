---
name: Aurelio — Private office
description: A quiet, precise workspace for recorded wealth and evidence-led trading.
colors:
  primary: "#d9c39b"
  primary-hover: "#ecdcc0"
  primary-container: "#2a2722"
  ground: "#101216"
  surface: "#191c21"
  tint: "#22262c"
  ink: "#f1f0eb"
  ink-soft: "#b0b5be"
  ink-faint: "#a2a8b1"
  rule: "#3c4450"
  positive: "#76d3b1"
  negative: "#f29c9c"
  warning: "#ecc47d"
  on-primary: "#211d17"
  light-ground: "#f6f5f2"
  light-surface: "#fffdf9"
  light-ink: "#1c2027"
  light-primary: "#70552e"
typography:
  display:
    fontFamily: "Archivo, sans-serif"
    fontSize: "2.25rem"
    fontWeight: 500
    lineHeight: 1.15
    letterSpacing: "-0.035em"
  section:
    fontFamily: "Archivo, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 500
    letterSpacing: "-0.02em"
  body:
    fontFamily: "Archivo, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.625
  data:
    fontFamily: "IBM Plex Mono, monospace"
    fontSize: "0.75rem"
    fontWeight: 400
rounded:
  control: "8px"
  panel: "12px"
  summary: "16px"
spacing:
  tight: "8px"
  control-x: "16px"
  panel: "20px"
  section: "32px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.control}"
    padding: "8px 16px"
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
    padding: "20px"
---

# Design System: Aurelio

## Overview

**Creative North Star: "Private office"**

Aurelio is a working wealth and trading dashboard, not a trading-performance advertisement. Graphite surfaces and a restrained champagne accent frame the data. Archivo makes navigation and explanations readable; Plex Mono aligns measurements without turning the whole interface into a console.

**Key Characteristics:**
- Clear page titles, compact navigation and generous section separation.
- Quiet outlined panels; financial tables retain their scanning density.
- Honest empty, unavailable, stale and unvalidated states.

## Colors

The normative runtime tokens are in `src/index.css`. Dark is the existing default; light and system choices remain available in Profile. The light palette uses warm paper surfaces and a darker bronze accent. All text tokens must pass the existing contrast suite on their actual fills.

**The Meaning Rule.** Champagne identifies controls, selection and single-series charts. Green, coral and amber mean gain, loss and warning; never use them as decoration. Legacy `olive` token names now carry the champagne/bronze accent so existing consumers stay compatible.

Chart identity uses the existing three fixed series slots. Never cycle colors or make an absent value look like zero.

## Typography

Fonts are self-hosted in `public/fonts`. `font-display` and `font-sans` use Archivo; `font-mono` uses IBM Plex Mono. Page headings scale from 28px to 36px. Section headings are 18px. Navigation is 13px, descriptions 14px, and financial grid cells remain compact. Numeric columns are tabular. The wealth figure scales from 40px to 68px. Currency figures stay on one line: mobile summaries and breakdowns use full-width rows; unusually long values can scroll inside their own box, never wrap mid-number or widen the document.

## Layout

The chat rail remains 56px wide, beside the workspace. The main header shares the content's measure: up to 1280px for data work and 1024px for reading. Navigation scrolls horizontally when the labels cannot fit. Main padding is 20px on phones and 32px from 640px upward. Sections are separated by 32px; internal groups use 8–20px.

Trading has plain anchor navigation to risk, predictions, lifecycle, mandates, research and strategies. Tables scroll inside their own containers; they must not widen the document. Keep source dates, units, omissions and reconciliation notes beside the figures they qualify.

## Elevation & Depth

Use surface steps and full hairline borders, not decorative shadows. Existing floating explainers and pickers keep their shadow tokens. A short, already-visible clip reveal belongs to the workspace entry only; reduced-motion preferences disable it.

## Shapes

Controls and active navigation have 8px corners; standard panels 12px; the wealth summary 16px. Status lamps are small circles. Empty states use a dashed full border and the existing libella mark, not an invented chart.

## Components

Use `btnClass`, `inputClass`, `cardClass`, `Section` and `StatCard` from `src/components/ui.tsx`. Primary buttons have clear labels and visible disabled states. Inputs retain monospaced data entry, bounded widths and accent focus rings. Chart/table switches are compact segmented controls with `aria-pressed`.

**The Evidence Rule.** Styling never upgrades an engine state or validation verdict. Preserve kill-switch confirmations, approval cards, provenance, loading and error handling. Engine-reported equity stays separate from ledger net worth.

## Do's and Don'ts

### Do:
- Use the shared tokens in SVG, canvas and third-party grids.
- Keep keyboard focus visible and respect reduced motion.
- Check both themes and narrow viewports with real-length content.

### Don't:
- Invent returns, equity history or operational status to fill space.
- Remove caveats or approval steps for visual simplicity.
- Use monospaced all-caps typography for every interface label.
