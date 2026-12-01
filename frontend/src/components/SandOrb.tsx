import { useEffect, useRef } from "react";

/* The live-voice "sand orb" (the idea comes from the Lawyer AI mobile app): a cloud of teal grains that flows freely. Every grain drifts on its own
   path around a ball, so there is no fixed grid and no hard edge: the cloud thickens and thins as it moves. It breathes slowly when idle, swirls faster
   and bursts outward with the loudness of your voice (the real microphone level, nothing simulated) while listening, draws together and spins while the
   task is being sent, and ripples once it is sent. Point at it and the grains scatter away from the pointer and flow back. */

export type OrbPhase = "idle" | "listening" | "sending" | "sent" | "error";

const TILT = 0.38;
const SPRING = 11;       // how softly scattered grains float back (lower = looser)
const DAMPING = 4.8;
const TEAL = ["#20808D", "#20808D", "#20808D", "#20808D", "#1FB8CD", "#8fdde7"];
const ERROR = ["#e11d48", "#fb7185", "#f43f5e"];

export function SandOrb({ phase, freq, size }: { phase: OrbPhase; freq: React.MutableRefObject<Uint8Array | null>; size: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const pointer = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    const cv = ref.current;
    if (!cv) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    cv.width = size * dpr;
    cv.height = size * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const k = size / 360;
    const COUNT = Math.round(2300 * Math.max(1, k * k * 0.9));
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const rnd = (() => { let s = 1234567; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); })();   // the same cloud every time

    // every grain: where it starts in the ball (the whole volume, thicker near the middle), its own axis and speed to flow around, its size and colour
    const p0 = new Float32Array(COUNT * 3), ax = new Float32Array(COUNT * 3), om = new Float32Array(COUNT), ph = new Float32Array(COUNT), sz = new Float32Array(COUNT), ci = new Uint8Array(COUNT);
    for (let i = 0; i < COUNT; i++) {
      const u = rnd() * 2 - 1, a = rnd() * Math.PI * 2, s = Math.sqrt(1 - u * u);
      const r = 0.62 + 0.38 * Math.cbrt(rnd());                 // a full, defined ball: most grains near the surface, some deeper
      p0.set([s * Math.cos(a) * r, u * r, s * Math.sin(a) * r], i * 3);
      const bu = rnd() * 2 - 1, ba = rnd() * Math.PI * 2, bs = Math.sqrt(1 - bu * bu);
      ax.set([bs * Math.cos(ba), bu, bs * Math.sin(ba)], i * 3);
      om[i] = (0.22 + rnd() * 0.45) * (rnd() < 0.5 ? -1 : 1);
      ph[i] = rnd() * 6.28;
      sz[i] = 0.75 + rnd() * rnd() * 1.1;                       // fine grains, hardly any big ones                         // mostly fine grains, a few big ones
      ci[i] = Math.floor(rnd() * 5);
    }
    const dx = new Float32Array(COUNT), dy = new Float32Array(COUNT), vx = new Float32Array(COUNT), vy = new Float32Array(COUNT);
    const R = size * 0.4, TOUCH = 70 * k, PUSH = 1100 * k;
    const cx = size / 2, cy = size / 2, cosT = Math.cos(TILT), sinT = Math.sin(TILT);
    let time = 0, amp = 0, level = 0, last = 0, raf = 0;

    const tick = (now: number) => {
      const dt = Math.min(0.05, last ? (now - last) / 1000 : 0.016);
      last = now;
      const phz = phaseRef.current;
      const data = freq.current;
      let raw = 0;
      if (phz === "listening" && data) {
        let sum = 0;
        const n = Math.min(48, data.length);
        for (let b = 2; b < n; b++) sum += data[b];
        raw = Math.min(1, (sum / Math.max(1, n - 2) / 255) * 3.2);
      }
      level += (raw - level) * Math.min(1, dt * 4);
      time += dt;
      const flow = reduce ? 0 : phz === "sending" ? 0.6 : phz === "listening" ? 0.16 + level * 0.3 : phz === "sent" ? 0.45 : 0.2;   // a calm, medium pace   // how fast the grains drift
      const target = phz === "listening" ? level : phz === "sent" ? 0.3 + 0.2 * Math.sin(time * 3) : phz === "sending" ? 0.1 : 0.04;
      amp += (target - amp) * Math.min(1, dt * 3);   // the swell follows your voice smoothly, never in a jitter
      const squeeze = phz === "sending" ? 0.82 : 1;
      const pts: { x: number; y: number; r: number; c: number; a: number; d: number }[] = [];
      const colors = phz === "error" ? ERROR : TEAL;

      for (let i = 0; i < COUNT; i++) {
        // flow: turn the grain's start point around its own axis (Rodrigues' rotation); each grain has its own speed, so the cloud keeps changing shape
        const th = time * flow * om[i] + ph[i];
        const c = Math.cos(th), s = Math.sin(th);
        const x = p0[i * 3], y = p0[i * 3 + 1], z = p0[i * 3 + 2];
        const kx = ax[i * 3], ky = ax[i * 3 + 1], kz = ax[i * 3 + 2];
        const dot = kx * x + ky * y + kz * z;
        let rx = x * c + (ky * z - kz * y) * s + kx * dot * (1 - c);
        let ry = y * c + (kz * x - kx * z) * s + ky * dot * (1 - c);
        let rz = z * c + (kx * y - ky * x) * s + kz * dot * (1 - c);
        // breathing / voice: the whole cloud swells, and each grain a little differently
        const swell = squeeze * (1 + amp * 0.16 * Math.sin(time * (0.7 + 0.9 * amp) + ph[i]) + (phz === "sent" ? 0.08 * Math.sin(time * 3.5 + ry * 5) : 0) + 0.025 * Math.sin(time * 0.6 + ph[i]));
        rx *= swell; ry *= swell; rz *= swell;
        const y2 = ry * cosT - rz * sinT, depth = rz * cosT + ry * sinT;
        const bx = cx + R * rx, by = cy + R * y2;
        const p = pointer.current;
        if (p) {
          const ox = bx + dx[i] - p.x, oy = by + dy[i] - p.y, d = Math.hypot(ox, oy);
          if (d < TOUCH && d > 0.001) { const push = (1 - d / TOUCH) * PUSH * dt; vx[i] += (ox / d) * push; vy[i] += (oy / d) * push; }
        }
        vx[i] += (-dx[i] * SPRING - vx[i] * DAMPING) * dt;
        vy[i] += (-dy[i] * SPRING - vy[i] * DAMPING) * dt;
        dx[i] += vx[i] * dt;
        dy[i] += vy[i] * dt;
        pts.push({ x: bx + dx[i], y: by + dy[i], r: sz[i] * k * (0.8 + 0.35 * depth), c: ci[i] % colors.length, a: 0.3 + 0.7 * (depth * 0.5 + 0.5), d: depth });
      }
      ctx.clearRect(0, 0, size, size);
      // far grains are faint and near grains solid: three brightness bands, one path per colour and band keeps it fast
      const bands: [number, number, number][] = [[0, 0.5, 0.55], [0.5, 0.75, 0.8], [0.75, 1.01, 1]];
      for (let ci2 = 0; ci2 < colors.length; ci2++) {
        for (const [lo, hi, alpha] of bands) {
          ctx.fillStyle = colors[ci2];
          ctx.globalAlpha = alpha;
          ctx.beginPath();
          for (const q of pts) {
            if (q.c !== ci2 || q.a < lo || q.a >= hi) continue;
            ctx.moveTo(q.x + q.r, q.y);
            ctx.arc(q.x, q.y, q.r, 0, Math.PI * 2);
          }
          ctx.fill();
        }
      }
      ctx.globalAlpha = 1;
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [size, freq]);

  const at = (e: React.PointerEvent) => {
    const r = ref.current!.getBoundingClientRect();
    pointer.current = { x: ((e.clientX - r.left) / r.width) * size, y: ((e.clientY - r.top) / r.height) * size };
  };
  return (
    <canvas ref={ref} style={{ width: size, height: size, touchAction: "none" }} onPointerMove={at} onPointerDown={at}
      onPointerLeave={() => { pointer.current = null; }} onPointerUp={() => { pointer.current = null; }} aria-hidden />
  );
}
