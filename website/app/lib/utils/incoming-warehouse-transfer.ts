const normalize=(value:any)=>String(value??"").trim().toLowerCase().replace(/[\s-]+/g,"_");

export const isIncomingFromOtherWarehouse=(item:any)=>{
  const sourceMode=normalize(item?.sourceMode||item?.source_mode);
  // A transfer ID can be present on ordinary warehouse-fulfillment records
  // for internal bookkeeping. Classify as Other Warehouse only when the
  // source mode explicitly identifies a warehouse-to-warehouse transfer.
  return sourceMode==="warehouse_to_warehouse_transfer";
};
