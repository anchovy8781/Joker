/** Simple line icons (24px grid, currentColor) — instead of emoji in navigation. */
const PATHS: Record<string, string> = {
  home: "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
  chart: "M3 3v18h18M7 15l4-4 3 3 6-7",
  trophy: "M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM7 6H4a3 3 0 0 0 3 4M17 6h3a3 3 0 0 1-3 4",
  chat: "M4 5h16v11H8l-4 4z",
  wallet: "M3 7h18v13H3zM3 7l3-4h12l3 4M16 13h2",
  target: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zm0-4a5 5 0 1 0 0-10 5 5 0 0 0 0 10zm0-4a1 1 0 1 0 0-2 1 1 0 0 0 0 2z",
  gift: "M3 9h18v4H3zM5 13h14v8H5zM12 9v12M12 9C10 4 6 5 7.5 8M12 9c2-5 6-4 4.5-1",
  edit: "M4 20h4L19 9l-4-4L4 16zM14 6l4 4",
  crown: "M3 8l4 4 5-7 5 7 4-4-2 11H5z",
  pulse: "M3 12h4l2-6 4 12 2-6h6",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
  bell: "M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0",
  menu: "M4 7h16M4 12h16M4 17h16",
  coin: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9 9h4.5a1.5 1.5 0 0 1 0 3H9h5a1.5 1.5 0 0 1 0 3H9M11 7v2M11 15v2",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0",
  layers: "M12 3l9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5",
  gavel: "M14 4l6 6M11 7l6 6M8 10l6-6M15 13l-9 9-3-3 9-9",
};

export function Icon({ name, className = "h-6 w-6" }: { name: string; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round"
      strokeLinejoin="round" className={className} aria-hidden>
      <path d={PATHS[name] ?? PATHS.home} />
    </svg>
  );
}
