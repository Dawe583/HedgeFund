const paths = {
  overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  capital: "M3 9h18 M5 10v8 M10 10v8 M15 10v8 M20 10v8 M3 21h18 M2 6l10-4 10 4z",
  risk: "M12 2 3 6v6c0 5 9 10 9 10s9-5 9-10V6z M8 12l3 3 5-6",
  research: "M9 3h6 M10 3v6L4 19q-1 2 2 2h12q3 0 2-2L14 9V3 M8 14h8",
  operations: "M8 4H5v17h14V4h-3 M8 2h8v4H8z M8 11h8 M8 15h5",
  reports: "M14 2H4v20h16V8z M14 2v6h6 M8 12h8 M8 16h8",
  arrow: "M5 12h14 M13 6l6 6-6 6",
  refresh: "M20 7A9 9 0 1 0 21 15 M20 2v6h-6",
  search: "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
  download: "M12 3v12 M7 10l5 5 5-5 M4 17v4h16v-4",
  plus: "M12 4v16 M4 12h16",
  check: "M5 12l4 4L19 6",
} as const;

export default function FundIcon({ name, size = 18 }: { name: keyof typeof paths; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}
