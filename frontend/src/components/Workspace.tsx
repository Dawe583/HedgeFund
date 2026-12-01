export function WorkspaceHeading({
  eyebrow,
  title,
  description,
}: {
  eyebrow: string;
  title: string;
  description: string;
}) {
  return (
    <header className="space-y-2 border-t border-rule pt-5">
      <p className="text-[0.65rem] font-medium uppercase tracking-[0.14em] text-olive">{eyebrow}</p>
      <h1 className="font-display text-5xl leading-none text-ink sm:text-6xl">{title}</h1>
      <p className="max-w-[68ch] text-sm text-ink-soft">{description}</p>
    </header>
  );
}

export function WorkspaceIndex({
  label,
  items,
}: {
  label: string;
  items: readonly (readonly [id: string, title: string])[];
}) {
  return (
    <nav aria-label={label} className="flex flex-wrap gap-x-6 gap-y-1 border-b border-rule pb-3">
      {items.map(([id, title]) => (
        <a key={id} href={`#${id}`} className="py-1 text-sm text-ink-soft underline-offset-4 hover:text-olive hover:underline">
          {title}
        </a>
      ))}
    </nav>
  );
}
