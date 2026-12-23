import type { Metadata } from "next";
import { SyncReceiver } from "@/components/programme/SyncReceiver";

export const metadata: Metadata = { title: "Update your lineup", robots: { index: false } };

export default function SyncPage() {
  return (
    <>
      <h1>Update your lineup</h1>
      <SyncReceiver />
    </>
  );
}
