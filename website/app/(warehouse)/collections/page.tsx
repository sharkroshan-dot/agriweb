import { redirect } from "next/navigation";

// Farm collection operations are consolidated in the Pickup Routes workspace.
export default function WarehouseCollectionsPage() {
  redirect("/pickup-routes");
}
