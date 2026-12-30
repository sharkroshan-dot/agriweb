import { redirect } from "next/navigation";

// All signed-in roles use the shared AgriConnect Official communication workspace.
export default function WarehouseMessagesPage() {
  redirect("/messages");
}
