const normalizeStatus=(value:any)=>String(value??"").trim().toLowerCase().replace(/[\s-]+/g,"_");

export const transferStatusCandidates=(order:any)=>[
  order?.destinationTransferStatus,
  order?.destination_transfer_status,
  order?.destinationTransfer?.status,
  order?.destinationTransferLeg?.status,
  order?.transferStatus,
  order?.transfer_status,
  order?.transferLegStatus,
  order?.currentTransferStatus,
  order?.warehouseFulfillmentStage,
  order?.status,
  ...(Array.isArray(order?.outgoingTransferStatuses)?order.outgoingTransferStatuses:[]),
].map(normalizeStatus).filter(Boolean);

export const destinationLegStatus=(order:any)=>{
  const statuses=transferStatusCandidates(order);
  if(statuses.some((status:string)=>["received","received_at_destination","destination_warehouse_received","destination_received","completed"].includes(status)))return "received_at_destination";
  if(statuses.some((status:string)=>["arrived","arrived_at_destination","destination_arrived","awaiting_destination_receipt","destination_warehouse_arrived_pending_receipt","destination_arrived_pending_receipt"].includes(status)))return "arrived_at_destination";
  if(statuses.some((status:string)=>["started","start","inprogress","in_progress","dispatched","in_transit","transfer_started","destination_warehouse_in_transit","destination_warehouse_transfer_in_transit"].includes(status)))return "in_transit";
  if(statuses.some((status:string)=>["team_assigned","pickup_team_assigned","assigned","partner_assigned","destination_warehouse_transfer_assigned"].includes(status)))return "assigned";
  if(statuses.some((status:string)=>["destination_warehouse_assignment_confirmed","destination_warehouse_transfer_pending","awaiting_transfer_manifest","manifest_created","awaiting_team_assignment","pending_team_assignment","transfer_pending"].includes(status)))return "awaiting_team_assignment";
  return statuses[0]||"";
};
