import { api } from "./client";

/* ScaleDown's two read-only surfaces: whether its task models are configured
   in this backend process, and the notes its paper research loop has written.

   Hand-written rather than taken from the generated schema, like market.ts:
   the research route is not in the OpenAPI document yet, and typing it by hand
   here keeps the panel's contract in one place. Nothing in this module writes —
   the loop runs on the backend, and the browser only reads what it left. */

export interface ScaleDownStatus {
  enabled: boolean;
  toolcall: boolean;
  forecast: boolean;
}

export interface ScaleDownNote {
  stamp: string;
  tool: string;
  text: string;
}

export interface ScaleDownResearch {
  notes: ScaleDownNote[];
  /** The newest note's stamp, or null when there are no notes. */
  updated_at: string | null;
}

// GET /api/scaledown/status — the three switches, as the process reads them.
export async function getScaleDownStatus(): Promise<ScaleDownStatus> {
  return (await api.get<ScaleDownStatus>("/api/scaledown/status")).data;
}

// GET /api/scaledown/research — the research loop's notes, oldest first.
export async function getScaleDownResearch(): Promise<ScaleDownResearch> {
  return (await api.get<ScaleDownResearch>("/api/scaledown/research")).data;
}

export interface CardFields {
  amount?: string;
  ticker?: string;
  side?: string;
  date?: string;
}

// POST /api/scaledown/card-fields — a validated proposal, never a write.
export async function extractCardFields(text: string): Promise<CardFields | null> {
  const response = await fetch("/api/scaledown/card-fields", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) return null;
  const body = (await response.json()) as { fields?: CardFields | null };
  return body.fields ?? null;
}
