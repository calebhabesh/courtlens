import type { Metadata } from "next";
import type { ReactNode } from "react";
import { TabbedPage } from "@/components/tabbed-page";
import { TABBED_PAGES } from "@/lib/route-consolidation";

// A plain title here would drop the root layout's template for the tabs below it.
export const metadata: Metadata = { title: { default: TABBED_PAGES.rapm.title, template: "%s · CourtLens" } };

export default function Layout({ children }: { children: ReactNode }) {
  return <TabbedPage page={TABBED_PAGES.rapm} template="research">{children}</TabbedPage>;
}
