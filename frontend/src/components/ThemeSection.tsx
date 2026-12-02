import { useSyncExternalStore } from "react";
import { chooseTheme, currentChoice, onChoiceChange } from "../themeRoot.ts";
import { readChoice, THEME_CHOICES, type ThemeChoice } from "./theme.ts";
import { cardClass, inputClass } from "./ui";

const LABEL: Record<ThemeChoice, string> = {
  system: "System",
  light: "Light",
  dark: "Dark",
  coastal: "Coastal",
  parchment: "Parchment",
  midnight: "Midnight",
};

export function ThemePicker() {
  const choice = useSyncExternalStore(onChoiceChange, currentChoice);
  return (
    <label className="inline-flex flex-wrap items-center gap-x-2 text-xs text-ink-soft">
      Theme
      <select className={inputClass + " text-ink"} value={choice} onChange={(e) => chooseTheme(readChoice(e.target.value))}>
        {THEME_CHOICES.map((c) => <option key={c} value={c}>{LABEL[c]}</option>)}
      </select>
    </label>
  );
}

export default function ThemeSection() {
  return (
    <section className={cardClass + " space-y-3 p-5"}>
      <h3 className="font-display text-xl leading-tight text-ink">Theme</h3>
      <p className="text-sm text-ink-soft">
        How Aurelio looks in this browser. System follows your computer's light or dark
        setting.
      </p>
      <ThemePicker />
      <p className="text-xs text-ink-faint">
        Applies at once, and is kept in this browser only: it is not part of your profile,
        and “Save profile” does not keep it.
      </p>
    </section>
  );
}
