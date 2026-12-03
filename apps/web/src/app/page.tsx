import { redirect } from "next/navigation";

import { getServerSession } from "@/lib/server-auth";
import { roleHomePath } from "@/lib/types";

export const dynamic = "force-dynamic";

export default async function RootPage() {
  const session = await getServerSession();
  if (!session) {
    redirect("/login?next=%2F");
  }
  if (session.user.must_change_password) {
    redirect("/change-password");
  }
  redirect(roleHomePath(session.user.role));
}
