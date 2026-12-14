import type { Metadata } from "next";
import type { ReactNode } from "react";
import { MethodologyFrame } from "@/components/methodology-frame";
import { TabbedPage } from "@/components/tabbed-page";
import { TABBED_PAGES } from "@/lib/route-consolidation";

// A plain title here would drop the root layout's template for the tabs below it.
export const metadata: Metadata = { title: { default: TABBED_PAGES.methodology.title, template: "%s · CourtLens" } };

/** Definitions under the Methodology tabs; Learning (RD06) under its own centred hero. */
export default function Layout({ children }: { children: ReactNode }) {
  return <MethodologyFrame bare={children} tabbed={<TabbedPage page={TABBED_PAGES.methodology} template="article">{children}</TabbedPage>} />;
}
