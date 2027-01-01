import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { PageCrashed } from "./PageCrashed";
import { RESCUE_URL } from "@/lib/firmLinks";

it("offers a retry and the rescue page, and never prints the error, which can name a client", () => {
  const html = renderToStaticMarkup(createElement(PageCrashed, { error: Object.assign(new Error("no matter for Pat Example"), { digest: "123" }), retry: () => undefined }));
  expect(html).toContain("Try again");
  expect(html).toContain(`href="${RESCUE_URL}"`);
  expect(html).toContain("Error code 123");
  expect(html).not.toContain("Pat Example");
});
