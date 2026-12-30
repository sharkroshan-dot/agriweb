import { redirect } from "next/navigation";

// Keep the legacy customer URL working, but route it to the unified
// AgriConnect Official inbox instead of rendering the old person-to-person chat.
export default function CustomerMessagesPage() {
  redirect("/messages");
}
