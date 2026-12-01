import type { AutoJob } from "../lib/api";

export const STATE_LABEL: Record<string, string> = {
  queued: "Waiting for the worker", working: "Claude is working", needs_approval: "Waiting for your OK", waiting_review: "Waiting for reviewers", done: "Done", failed: "Failed", cancelled: "Cancelled",
};
export const STATE_TONE: Record<string, "slate" | "green" | "red" | "amber" | "sky"> = {
  queued: "slate", working: "sky", needs_approval: "amber", waiting_review: "amber", done: "green", failed: "red", cancelled: "slate",
};

export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

export function took(job: Pick<AutoJob, "started" | "ended">): string {
  if (!job.started) return "not started";
  return duration((job.ended ?? Date.now() / 1000) - job.started);
}

export const clock = (t: number) => new Date(t * 1000).toLocaleString();

export function ago(t: number): string {
  return `${duration(Date.now() / 1000 - t)} ago`;
}

export const STAGES = ["Heard", "Planned", "Coding", "PR raised", "Reviewed", "Release PR", "Merged"];
export const STAGE_COLOR = ["#94a3b8", "#6366f1", "#06b6d4", "#f59e0b", "#a855f7", "#ec4899", "#10b981"];
