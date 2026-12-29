
import type { CaseReview, CaseReviewAnswer } from "./caseReviewTypes";

export function reviewDraftId(review: Pick<CaseReview, "review_date" | "versions">): string {
  return `case-review:${review.versions.some((v) => v.review_date === review.review_date) ? review.review_date : "new"}`;
}

export function answersWithDraft(stored: Record<string, CaseReviewAnswer>, draft: Partial<Record<string, CaseReviewAnswer>>): Record<string, CaseReviewAnswer> | null {
  const typed = Object.entries(draft ?? {}).filter((entry): entry is [string, CaseReviewAnswer] => !!entry[1] && typeof entry[1] === "object" && JSON.stringify(entry[1]) !== JSON.stringify(stored[entry[0]]));
  return typed.length > 0 ? { ...stored, ...Object.fromEntries(typed) } : null;
}
