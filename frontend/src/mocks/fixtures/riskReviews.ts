import type { Page, Review, reviews } from "../../api/riskReviews.ts";
import { ApiError } from "../../api/errors.ts";

export function demoReviews(manager: boolean): typeof reviews {
  const now = Date.now();
  const items: Review[] = [4, 0, 3, null, null, null].map((votes, index) => ({
    review_id: index + 1, ticket_id: "DEMO-M5-" + (index + 1), version: 1, dossier_version: 1,
    dossier_hash: "a".repeat(64), policy_version: null, targets: ["R", "S"],
    status: index === 1 ? "claimed" : "open", handoff_status: "REVIEW_REQUIRED",
    // như backend: chỉ SPLIT và PENDING_CONFIRMATION có phiếu
    reason: votes === null ? (index === 4 ? "POLICY_GAP" : "MISSING_CONTEXT") : votes === 3 ? "SPLIT" : "PENDING_CONFIRMATION",
    items: ["F2", "F3"].map(id => ({
      id, source: "backend", kind: "fact", state: index === 5 ? "expired" : index >= 3 ? "unknown" : "known",
      expires_at: index === 5 ? new Date(now - 1000).toISOString() : null,
    })),
    calls: votes === null ? (index === 3 ? 5 : 0) : 5, votes_approval: votes,
    votes_escalate_l2: votes === null ? null : 5 - votes,
    suggested_route: votes === 4 ? "APPROVAL" : votes === 0 ? "ESCALATE_L2" : null,
    no_assignee: index === 4, overdue: index === 5, deadline: new Date(now + (index === 5 ? -1 : 1) * 3600000).toISOString(),
    claimed_at: null, created_at: new Date(now).toISOString(), can_claim: index !== 1 || manager, can_verify: false,
  }));
  const page: Page = { items, manual: [{ ticket_id: "DEMO-M5-7", reason: "INVALID_DATA" }], has_more: false };
  function current(id: number, version: number) {
    const row = page.items.find(item => item.review_id === id);
    if (!row || row.version !== version) throw new ApiError(409, "review_changed");
    return row;
  }
  return {
    async list() { return structuredClone(page); },
    async claim(id, { version }) {
      const row = current(id, version);
      if (!row.can_claim) throw new ApiError(409, "already_claimed");
      row.version++;
      row.status = "claimed";
      row.can_claim = row.no_assignee = false;
      row.can_verify = row.items.some(item => item.state === "known");
      return structuredClone(row);
    },
    async verify(id, body) {
      const row = current(id, body.version);
      if (!row.can_verify || row.dossier_hash !== body.dossier_hash) throw new ApiError(409, "review_changed");
      page.items = page.items.filter(item => item !== row);
    },
  };
}
