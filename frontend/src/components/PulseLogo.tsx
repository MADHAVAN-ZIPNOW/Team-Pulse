import { useId } from "react";

/* The Claude · Team Pulse mark: a ball of teal grains (the same sand as the talking orb) with a heartbeat line through it. */
export function PulseLogo({ size = 44 }: { size?: number }) {
  const id = useId();
  const dots = Array.from({ length: 60 }, (_, i) => {
    const r = Math.sqrt((i + 0.5) / 60);
    const a = i * 2.39996;                                   // golden angle: an even, natural spread
    return { x: 50 + Math.cos(a) * r * 38, y: 50 + Math.sin(a) * r * 38, s: 1.5 + (i % 3) * 0.55, c: i % 4 === 0 ? "#1FB8CD" : "#20808D" };
  });
  const beat = "12,54 33,54 42,35 54,73 65,45 71,54 88,54";
  return (
    <svg viewBox="0 0 100 100" width={size} height={size} role="img" aria-label="Claude in Team Pulse">
      <defs>
        <linearGradient id={`${id}g`} x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#7fd9e4" /><stop offset="1" stopColor="#20808D" /></linearGradient>
      </defs>
      <circle cx="50" cy="50" r="47" fill="#eefafb" stroke={`url(#${id}g)`} strokeWidth="3.5" />
      {dots.map((d, i) => <circle key={i} cx={d.x} cy={d.y} r={d.s} fill={d.c} opacity={0.55 + (i % 5) * 0.09} />)}
      <polyline points={beat} fill="none" stroke="#ffffff" strokeWidth="10" strokeLinecap="round" strokeLinejoin="round" />
      <polyline points={beat} fill="none" stroke="#0f6f7c" strokeWidth="4.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
