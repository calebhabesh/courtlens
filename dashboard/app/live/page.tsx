import type { Metadata } from "next";
import { Suspense } from "react";
import { LiveWorkspace } from "@/components/live-workspace";

export const metadata: Metadata = { title: "Live NBA Scores" };

export default function LivePage() { return <Suspense fallback={null}><LiveWorkspace /></Suspense>; }
