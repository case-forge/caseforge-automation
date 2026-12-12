import { CATEGORY_PILL_FLAGS, NMO_CAO_CATEGORY, ORDER_TYPE_LABELS } from "@/lib/types";
import { normaliseOrderText } from "@/lib/orderText";

export function matterTextOf(
  orderTags: string[],
  orderText: string | null | undefined,
  flags: Record<string, boolean> | undefined,
): string {
  const base = orderTags.map((code) => ORDER_TYPE_LABELS[code]).join(", ") || normaliseOrderText(orderText);
  const have = base.toLowerCase();
  const others = CATEGORY_PILL_FLAGS.filter((c) => c.name.startsWith("cat_") && c.name !== NMO_CAO_CATEGORY && flags?.[c.name])
    .map((c) => c.menu ?? c.label)
    .filter((name) => !have.includes(name.toLowerCase()));
  return [base, ...others].filter(Boolean).join(", ");
}
