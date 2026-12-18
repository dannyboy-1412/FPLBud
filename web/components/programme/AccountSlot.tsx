import Link from "next/link";
import { AccountMenu } from "@/components/programme/AccountMenu";
import { getSignedIn } from "@/lib/server/session";

export async function AccountSlot() {
  const signedIn = await getSignedIn();
  if (!signedIn) {
    return (
      <Link href="/login" className="masthead-signin">
        <span>Sign in</span>
      </Link>
    );
  }
  return <AccountMenu initial={signedIn.initial} />;
}
