const normalize=(value:any)=>String(value??"").trim().toLowerCase().replace(/[\s-]+/g,"_");

export const isIncomingFromOtherWarehouse=(item:any)=>{
  const sourceMode=normalize(item?.sourceMode||item?.source_mode);
  return sourceMode==="warehouse_to_warehouse_transfer"||
    Boolean(item?.warehouseTransferId||item?.warehouse_transfer_id);
};
