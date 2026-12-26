import { ApiError } from "./errors.ts";
import { api } from "./http.ts";
import type { components, paths } from "./schema.gen.ts";
import { recordServerDate } from "./serverClock.ts";

export type Review = components["schemas"]["RiskReviewOut"];
export type Page = components["schemas"]["RiskReviewPage"];
type Claim = paths["/api/risk-reviews/{review_id}/claim"]["post"]["requestBody"]["content"]["application/json"];
type Verify = paths["/api/risk-reviews/{review_id}/verify"]["post"]["requestBody"]["content"]["application/json"];
const base = "/api/risk-reviews";

export const reviews = {
  async list() {
    const result = await api.request<Page>(base + "?limit=100");
    recordServerDate(result.headers);
    return result.data;
  },
  async claim(id: number, body: Claim) {
    return (await api.request<Review>(base + "/" + id + "/claim", { method: "POST", json: body })).data;
  },
  async verify(id: number, body: Verify) {
    const result = await api.request<components["schemas"]["RiskReviewAccepted"]>(base + "/" + id + "/verify", { method: "POST", json: body });
    if (result.status !== 202 || result.data.review_id !== id || result.data.status !== "accepted") throw new ApiError(502, null);
  },
};
