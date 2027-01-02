"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeftRight, ArrowRight, CheckCircle2, Leaf, MapPin, Package, RefreshCw, Route, Search, Truck, Warehouse, X } from "lucide-react";
import toast from "react-hot-toast";
import { Card, CardContent } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Input } from "../../../components/ui/input";
import { api } from "../../../lib/api/client";
import { getWarehouseDispatchStage } from "../../../lib/utils/warehouse-dispatch-stage";
import { destinationLegStatus, transferStatusCandidates } from "../../../lib/utils/warehouse-transfer-status";

type Source = "farmer" | "warehouse";
type RouteKey = "nearby" | "same_district" | "inter_district" | "multi_warehouse" | "business_delivery" | "route_review";
const ROUTES: {key:RouteKey;label:string;description:string}[] = [
  {key:"nearby",label:"Nearby Direct Delivery",description:"Same district and within 15 km of the current warehouse."},
  {key:"same_district",label:"Same-District Warehouse Route",description:"Same district and more than 15 km; use the configured local hub."},
  {key:"inter_district",label:"Inter-District Warehouse Transfer",description:"Different district; transfer to a warehouse physically in the delivery district."},
  {key:"multi_warehouse",label:"Multi-Warehouse Consolidation",description:"One customer order needs portions from multiple source warehouses."},
  {key:"business_delivery",label:"B2B Business Delivery",description:"Consolidated business orders ready for final delivery partner assignment."},
  {key:"route_review",label:"Route Review Required",description:"Review missing location details and routing exceptions before dispatch."},
];
const ROUTE_OPERATION_STEPS: Record<RouteKey,string[]> = {
  nearby:["Verify Distance","Assign Delivery Partner","Confirm Delivery Route","Start Delivery","Arrive at Customer","Confirm Delivery"],
  same_district:["Verify District","Identify Configured Local Hub","Plan Transfer Route","Assign Pickup Team","Dispatch to Local Hub","Confirm Hub Receipt","Assign Final Delivery Partner","Confirm Delivery"],
  inter_district:["Verify Destination District","Identify Destination Warehouse","Assign Transfer Team","Confirm Transfer Route","Collect from Source Warehouse","Dispatch to Destination Warehouse","Confirm Destination Receipt","Assign Final Delivery Partner","Plan Final Delivery","Confirm Delivery"],
  multi_warehouse:["Identify Source Warehouses","Review Order Portions","Assign Transfer Teams","Dispatch Portions","Receive All Portions","Verify Quantities","Complete Consolidation","Identify Final Delivery Route","Assign Delivery Partner","Confirm Delivery"],
  business_delivery:["Confirm Consolidation Complete","Verify Destination Warehouse","Select Approved Delivery Partner","Check Vehicle Capacity","Assign Partner & Dispatch","Business Handover"],
  route_review:["Verify Current Warehouse","Review Customer Address and District","Resolve Missing Route Data","Recalculate Delivery Distance"],
};
const norm=(v:any)=>String(v??"").trim().toLowerCase().replace(/[\s-]+/g,"_");
const normDistrict=(v:any)=>{
  let key=String(v??"").trim().toLowerCase().replace(/[^a-z0-9]+/g," ").replace(/\s+/g," ").trim();
  key=key.replace(/ district$/,"").replace(/ dist$/,"");
  const aliases:Record<string,string>={
    trichy:"tiruchirappalli",trichirapalli:"tiruchirappalli",tiruchirapalli:"tiruchirappalli",
    manachanallur:"tiruchirappalli","manachanallur taluk":"tiruchirappalli",
    chettikulam:"perambalur",tirupur:"tiruppur",tanjore:"thanjavur",
  };
  return aliases[key]||key;
};
const hubPoint=(value:any):{lat:number;lng:number}|null=>{
  if(!value||typeof value!=="object")return null;
  const nested=value.location||value.deliveryLocation||value.geo||value.coordinates||value;
  if(Array.isArray(nested)&&nested.length>=2){
    const lng=Number(nested[0]),lat=Number(nested[1]);
    return Number.isFinite(lat)&&Number.isFinite(lng)&&Math.abs(lat)<=90&&Math.abs(lng)<=180?{lat,lng}:null;
  }
  if(nested&&typeof nested==="object"){
    const coords=nested.coordinates;
    if(Array.isArray(coords)&&coords.length>=2){
      const lng=Number(coords[0]),lat=Number(coords[1]);
      if(Number.isFinite(lat)&&Number.isFinite(lng)&&Math.abs(lat)<=90&&Math.abs(lng)<=180)return {lat,lng};
    }
    const lat=Number(nested.lat??nested.latitude),lng=Number(nested.lng??nested.lon??nested.longitude);
    if(Number.isFinite(lat)&&Number.isFinite(lng)&&Math.abs(lat)<=90&&Math.abs(lng)<=180)return {lat,lng};
  }
  return null;
};
const geoDistanceKm=(a:any,b:any)=>{
  const p=hubPoint(a),q=hubPoint(b);if(!p||!q)return null;
  const rad=(n:number)=>n*Math.PI/180, dLat=rad(q.lat-p.lat),dLng=rad(q.lng-p.lng);
  const h=Math.sin(dLat/2)**2+Math.cos(rad(p.lat))*Math.cos(rad(q.lat))*Math.sin(dLng/2)**2;
  return 6371.0088*2*Math.atan2(Math.sqrt(h),Math.sqrt(1-h));
};
const orderDestinationPoint=(o:any)=>hubPoint(o.deliveryLocation)||hubPoint(o.deliveryAddress)||hubPoint(o.deliveryAddress?.address)||hubPoint(o.shippingAddress)||hubPoint(o.shippingAddress?.address)||hubPoint(o.customerLocation)||hubPoint(o.location);
const orderRouteDistance=(o:any)=>{
  // Once a transfer is received, the current destination warehouse becomes
  // the origin for the next customer-delivery leg. Do not reuse farm/source GPS.
  const destinationRole=norm(o.currentWarehouseRole)==="destination";
  const currentWarehousePoint=o.currentWarehouseLocation||o.currentWarehouse?.location
    ||(destinationRole?(o.destinationWarehouseLocation||o.destinationWarehouse?.location):(o.sourceWarehouseLocation||o.sourceWarehouse?.location))
    ||o.warehouseLocation||o.warehouse?.location;
  const calculated=geoDistanceKm(currentWarehousePoint,orderDestinationPoint(o));
  if(calculated!==null&&Number.isFinite(calculated)&&calculated>=0&&calculated<=1000)return calculated;
  // Only trust a plausible server-calculated warehouse-to-customer distance.
  // Reject stale farm-leg / swapped-coordinate values.
  const saved=Number(o.routeDistanceKm);
  if(o.routeDistanceKm!==null&&o.routeDistanceKm!==undefined&&o.routeDistanceKm!==""&&Number.isFinite(saved)&&saved>=0&&saved<=1000)return saved;
  return null;
};
const orderDestinationLocality=(o:any)=>{
  const a=o.deliveryAddress||o.shippingAddress||{};
  return normDistrict(a.locality||a.area||a.village||a.town||a.city||a.municipality||o.deliveryLocality||o.deliveryVillage||o.deliveryTown||o.deliveryCity);
};
const orderDestinationDistrict=(o:any)=>{
  const delivery=o.deliveryAddress||o.shippingAddress||o.customerAddress||{};
  const nested=delivery.address&&typeof delivery.address==="object"?delivery.address:{};
  const location=delivery.location&&typeof delivery.location==="object"?delivery.location:{};
  const topLevelLocation=o.deliveryLocation&&typeof o.deliveryLocation==="object"?o.deliveryLocation:{};
  return normDistrict(
    delivery.district||delivery.districtName||delivery.district_name
    ||nested.district||nested.districtName||nested.district_name
    ||location.district||location.districtName
    ||topLevelLocation.district||topLevelLocation.districtName
    ||o.deliveryDistrict||o.deliveryDistrictName||o.customerDistrict
    ||o.destinationDistrict||o.destinationDistrictName
    ||o.district
  );
};
const localHubAvailableCapacity=(hub:any)=>{
  const explicit=hub.availableCapacity??hub.available_capacity??hub.availableCapacityKg
    ??hub.remainingCapacity??hub.capacityAvailable;
  if(explicit!==undefined&&explicit!==null){
    const value=Number(explicit);
    return Number.isFinite(value)?Math.max(0,value):0;
  }
  const total=Number(hub.capacity??hub.totalCapacity??hub.storageCapacity??hub.capacityKg??hub.maxCapacity??hub.maxCapacityKg??0);
  const used=Number(hub.usedCapacity??hub.occupiedCapacity??hub.reservedCapacity??0);
  return Number.isFinite(total)&&Number.isFinite(used)?Math.max(0,total-used):0;
};
const localHubAddressText=(hub:any)=>{
  const raw=hub?.address;
  if(typeof raw==="string"&&raw.trim())return raw.trim();
  const address=raw&&typeof raw==="object"?raw:{};
  const nested=address.address&&typeof address.address==="object"?address.address:{};
  const parts=[
    address.addressLine1,address.line1,address.street,address.addressLine2,address.line2,
    nested.addressLine1,nested.line1,nested.street,nested.addressLine2,nested.line2,
    typeof address.address==="string"?address.address:null,
    typeof nested.address==="string"?nested.address:null,
    address.locality,address.area,address.village,address.town,address.city,address.district,
    nested.locality,nested.area,nested.village,nested.town,nested.city,nested.district,
    address.state,nested.state,address.postalCode,address.pincode,address.zipCode,
    nested.postalCode,nested.pincode,nested.zipCode,address.country,nested.country,
  ];
  return [...new Set(parts.filter((part:any)=>typeof part==="string"&&part.trim()).map((part:any)=>part.trim()))].join(", ")
    ||String(hub?.district||hub?.districtName||"Address not provided");
};
const localHubIsEligibleForRecommendation=(hub:any)=>{
  if(!hub||hub.deletedAt!==null&&hub.deletedAt!==undefined&&hub.deletedAt!==false&&hub.deletedAt!=="")return false;
  const facility=norm(hub.facilityType||hub.facility_type);
  if(!["local_hub","localhub"].includes(facility)&&hub.isLocalFulfillmentHub!==true)return false;
  if(hub.isActive===false)return false;
  const status=norm(hub.status);
  if(status&&!["active","approved","operational"].includes(status))return false;
  if(hub.isActive!==true&&!["active","approved","operational"].includes(status))return false;
  const approval=norm(hub.approvalStatus||hub.approval_status);
  const legacyManagerApproved=Boolean(hub.managerId)&&!approval&&hub.isApproved!==false;
  return ["approved","active"].includes(approval)||hub.isApproved===true||legacyManagerApproved;
};
const localHubAreaKey=(value:any)=>{
  let key=String(value??"").trim().toLowerCase();
  key=key.replace(/\b(manchanallur|manachanalur|manachanalloor)\b/g,"manachanallur")
    .replace(/\b(taluk|taluka|tehsil|sub[ -]?district|local[ -]?hub|hub)\b/g," ")
    .replace(/[^a-z0-9]+/g,"");
  return ["manchanallur","manachanalur","manachanalloor"].includes(key)?"manachanallur":key;
};
const localHubAreaAliases=(hub:any)=>{
  const address=hub.address&&typeof hub.address==="object"?hub.address:{};
  const nested=address.address&&typeof address.address==="object"?address.address:{};
  const raw=[
    hub.serviceAreas,hub.serviceAreaTaluks,hub.coveredTaluks,hub.taluks,
    hub.assignedTaluks,hub.talukMappings,hub.taluk,hub.talukName,
    hub.locality,hub.area,hub.village,hub.town,hub.city,hub.name,hub.warehouseName,
    address.locality,address.area,address.village,address.town,address.city,address.address,
    address.addressLine1,nested.locality,nested.area,nested.village,nested.town,
    nested.city,nested.address,nested.addressLine1,
  ];
  const values=raw.flatMap((item:any)=>Array.isArray(item)?item:[item]).flatMap((item:any)=>{
    if(item&&typeof item==="object")return [item.name,item.taluk,item.talukName,item.label,item.value,item.locality,item.village,item.town,item.address];
    return typeof item==="string"?[item,...item.split(/[,;/|]/)]:[];
  });
  return new Set(values.map(localHubAreaKey).filter(Boolean));
};
const localHubRequiredQuantity=(order:any)=>{
  const items=Array.isArray(order.items)?order.items:[];
  const total=items.reduce((sum:number,item:any)=>sum+Number(item.quantity??item.orderedQuantity??item.expectedQuantity??0),0);
  return total||Number(order.totalQuantity||order.quantity||0);
};
const localHubTalukAndLocality=(order:any)=>{
  const address=order.deliveryAddress||order.shippingAddress||order.customerAddress||{};
  const nested=address.address&&typeof address.address==="object"?address.address:{};
  const taluk=order.deliveryTaluk||order.deliveryTalukName||order.taluk||order.talukName||order.subDistrict
    ||address.taluk||address.talukName||address.taluka||address.subDistrict
    ||nested.taluk||nested.talukName||nested.taluka||nested.subDistrict||"";
  const locality=address.locality||address.area||address.village||address.town||address.city||address.municipality
    ||nested.locality||nested.area||nested.village||nested.town||nested.city
    ||order.deliveryLocality||order.deliveryVillage||order.deliveryTown||order.deliveryCity||"";
  const district=orderDestinationDistrict(order);
  return {
    taluk:localHubAreaKey(taluk||(locality&&normDistrict(locality)!==district?locality:"")),
    locality:localHubAreaKey(locality),
    district,
    addressText:localHubAreaKey(getDeliveryAddress(order)),
  };
};
const localHubCandidatesForOrder=(order:any,hubs:any[])=>{
  const destination=localHubTalukAndLocality(order);
  if(!destination.district||(!destination.taluk&&!destination.locality&&!destination.addressText))return [];
  return (hubs||[]).filter((hub:any)=>{
    if(!localHubIsEligibleForRecommendation(hub))return false;
    const hubDistrict=normDistrict(hub.district||hub.districtName||hub.address?.district||hub.address?.districtName);
    if(hubDistrict!==destination.district)return false;
    const aliases=localHubAreaAliases(hub);
    return Boolean(
      (destination.taluk&&aliases.has(destination.taluk))
      ||(destination.locality&&aliases.has(destination.locality))
      ||Array.from(aliases).some((alias:string)=>alias.length>=5&&alias!==destination.district&&destination.addressText.includes(alias))
    );
  }).filter((hub:any)=>{
    const available=localHubAvailableCapacity(hub);
    const required=localHubRequiredQuantity(order);
    return available>0&&(!required||available>=required);
  }).sort((a:any,b:any)=>localHubAvailableCapacity(b)-localHubAvailableCapacity(a));
};
const recommendedLocalHub=(order:any,hubs:any[])=>{
  const candidates=localHubCandidatesForOrder(order,hubs);
  if(!candidates.length)return null;
  return {...candidates[0],_recommendationSource:"taluk-service-area",_availableCapacity:localHubAvailableCapacity(candidates[0])};
};
const orderCurrentWarehouseDistrict=(row:any)=>{
  const destinationRole=norm(row.currentWarehouseRole)==="destination";
  const current=row.currentWarehouse&&typeof row.currentWarehouse==="object"?row.currentWarehouse:{};
  const currentAddress=current.address&&typeof current.address==="object"?current.address:{};
  const source=row.sourceWarehouse&&typeof row.sourceWarehouse==="object"?row.sourceWarehouse:{};
  const sourceAddress=source.address&&typeof source.address==="object"?source.address:{};
  const candidates=destinationRole?[
    row.currentWarehouseDistrict,row.destinationWarehouseDistrict,row.destinationWarehouse?.district,
    current.district,current.districtName,currentAddress.district,currentAddress.districtName,
    row.currentWarehouseLocation?.district,row.currentWarehouseLocation?.districtName,
  ]:[
    row.currentWarehouseDistrict,current.district,current.districtName,currentAddress.district,currentAddress.districtName,
    row.warehouseDistrict,row.sourceWarehouseDistrict,row.sourceDistrict,
    source.district,source.districtName,sourceAddress.district,sourceAddress.districtName,
    row.currentWarehouseLocation?.district,row.currentWarehouseLocation?.districtName,
    row.sourceWarehouseLocation?.district,row.sourceWarehouseLocation?.districtName,
    row.warehouse?.district,row.warehouse?.address?.district,
  ];
  return normDistrict(firstText(...candidates));
};
function classify(row:any,source:Source):RouteKey {
  const raw=norm(row.routeCategory||row.farmerFulfillmentRouteType||row.warehouseRouteCategory);
  const consolidationComplete=["consolidated","complete","completed"].includes(norm(row.consolidationStatus||row.warehouseFulfillmentStage));
  // Multi-warehouse portions remain in consolidation until the receiving
  // warehouse has completed consolidation. After that, normal district routing
  // is recalculated from the current responsible warehouse.
  if((raw==="multi_warehouse"||raw==="consolidation")&&!consolidationComplete) return "multi_warehouse";

  // District comparison is always the first route decision. A source/receiving
  // warehouse in another district must use the inter-district route even when
  // the customer is nearby or the street/locality snapshot is incomplete.
  const from=orderCurrentWarehouseDistrict(row);
  const to=orderDestinationDistrict(row);
  if(!from||!to)return "route_review";
  if(from!==to)return "inter_district";

  // A same-district route requires a verified warehouse-to-customer distance.
  // Do not infer Local Hub routing just because GPS/distance is missing.
  if(!hasCompleteDeliveryAddress(row))return "route_review";
  const distance=orderRouteDistance(row);
  if(distance===null||!Number.isFinite(distance)||distance<0)return "route_review";
  const thresholdRaw=Number(row.nearbyThresholdKm??15);
  const threshold=Number.isFinite(thresholdRaw)&&thresholdRaw>0?thresholdRaw:15;
  return distance<=threshold?"nearby":"same_district";
}
const statusText=(v:any)=>String(v??"Unknown").replace(/_/g," ");
const firstText=(...values:any[])=>values.find(v=>v!==null&&v!==undefined&&String(v).trim()!==""&&typeof v!=="object");
const isDatabaseId=(value:any)=>/^[a-f0-9]{24}$/i.test(String(value??"").trim());
const readableOrderReference=(x:any,source:"farmer"|"warehouse")=>{
  const candidates=[x.orderNumber,x.customerOrderNumber,x.orderNo,x.referenceNumber,x.displayOrderNumber,x.order?.orderNumber,x.order?.orderNo,x.order?.referenceNumber];
  const reference=candidates.find(v=>v!==null&&v!==undefined&&String(v).trim()!==""&&!isDatabaseId(v));
  return reference?String(reference):source==="warehouse"?"Warehouse order · Reference unavailable":"Farmer order · Reference unavailable";
};
const isBusinessFulfillmentOrder=(x:any)=>{
  const nested=x.order||x.request||x.parentOrder||{};
  const reference=String(x.orderNumber||x.customerOrderNumber||x.orderNo||x.referenceNumber||nested.orderNumber||nested.orderNo||"").trim().toUpperCase();
  const buyerType=norm(x.buyerType||x.customerType||x.orderType||nested.buyerType||nested.customerType||nested.orderType);
  const requestType=norm(x.requestType||nested.requestType);
  const businessId=x.businessId||x.businessUserId||x.organizationId||x.business||nested.businessId||nested.businessUserId||nested.organizationId;
  return reference.startsWith("BR-")||["business","b2b","organization","bulk_event"].includes(buyerType)||Boolean(businessId)||Boolean(x.isBusinessOrder||x.isB2B||nested.isBusinessOrder||nested.isB2B)||Boolean(requestType&&["business","b2b","bulk_event","recurring_supply"].some(v=>requestType.includes(v)));
};
const isFarmerFulfillmentOrder=(x:any)=>{
  const nested=x.order||x.request||x.parentOrder||{};
  const method=norm(x.fulfillmentMethod||x.fulfillmentRoute||x.fulfillment_route||nested.fulfillmentMethod||nested.fulfillmentRoute||nested.fulfillment_route);
  return ["farmer","farm_direct","farmer_fulfillment","farmer_fulfillment_transfer"].includes(method)
    || norm(x.routeCategory||x.farmerFulfillmentRouteType)==="farmer_fulfillment_transfer"
    || norm(x.logisticsMode||nested.logisticsMode).startsWith("farmer_to_");
};
const getBuyerName=(x:any)=>{
  const buyer=x.customer||x.buyer||x.business||x.customerDetails||x.buyerDetails||x.user||x.deliveryContact||{};
  const address=x.deliveryAddress||x.shippingAddress||x.customerAddress||{};
  return firstText(x.customerName,x.buyerName,x.businessName,x.business?.businessName,x.customer?.fullName,x.customer?.name,x.customer?.businessName,x.buyer?.name,x.buyer?.businessName,x.customerDetails?.name,x.customerDetails?.fullName,x.buyerDetails?.name,x.user?.name,x.deliveryContact?.name,address.contactName,address.name,x.recipientName) || "Customer name not provided";
};
const hasCompleteDeliveryAddress=(x:any)=>{
  const raw=x.deliveryAddress||x.shippingAddress||x.customerAddress||x.deliveryContact?.address||x.address;
  const a=raw&&typeof raw==="object"?raw:{};
  const nested=a.address&&typeof a.address==="object"?a.address:{};
  const addressLine=firstText(a.addressLine1,a.address_line1,a.streetAddress,a.street,a.line1,nested.addressLine1,nested.address_line1,nested.streetAddress,nested.street,x.deliveryAddressLine,x.shippingAddressLine,typeof raw==="string"?raw:"");
  const locality=firstText(a.locality,a.area,a.village,a.town,a.city,a.municipality,nested.locality,nested.area,nested.village,nested.town,nested.city,nested.municipality,x.deliveryLocality,x.deliveryArea,x.deliveryVillage,x.deliveryTown,x.deliveryCity);
  const district=firstText(a.district,a.districtName,a.district_name,nested.district,nested.districtName,nested.district_name,x.deliveryDistrict,x.deliveryDistrictName,x.customerDistrict,x.destinationDistrict,x.district);
  const state=firstText(a.state,nested.state,x.deliveryState,x.state);
  const pincode=String(firstText(
    a.zipCode,a.zip_code,a.postalCode,a.postal_code,a.pincode,a.pinCode,a.zip,
    nested.zipCode,nested.zip_code,nested.postalCode,nested.postal_code,nested.pincode,nested.pinCode,nested.zip,
    x.deliveryPincode,x.deliveryPinCode,x.deliveryPostalCode,x.postalCode
  )||"").replace(/\s/g,"");
  // Route grouping needs a usable street/locality and customer district.
  // Do not send an otherwise valid checkout address to Route Review only
  // because legacy order snapshots omitted optional state/PIN aliases.
  // State and PIN remain mandatory in the explicit address-correction form.
  return Boolean(
    addressLine
    && String(addressLine).trim().length >= 5
    && locality
    && district
  );
};
const getDeliveryAddress=(x:any)=>{
  const raw=x.deliveryAddress||x.shippingAddress||x.customerAddress||x.deliveryContact?.address||x.address;
  if(typeof raw==="string"&&raw.trim())return raw.trim();
  const address=raw&&typeof raw==="object"?raw:{};
  const nested=address.address&&typeof address.address==="object"?address.address:{};
  const parts=[
    address.addressLine1,address.addressLine2,address.line1,address.line2,
    address.street,address.streetAddress,address.building,address.apartment,
    nested.addressLine1,nested.addressLine2,nested.line1,nested.line2,nested.street,nested.streetAddress,
    typeof address.address==="string"?address.address:null,
    address.landmark,address.locality,address.area,address.village,address.town,
    address.city,address.municipality,address.district,address.state,
    nested.landmark,nested.locality,nested.area,nested.village,nested.town,
    nested.city,nested.municipality,nested.district,nested.state,
    address.postalCode||address.zipCode||address.pincode,address.country,
    x.deliveryAddressLine,x.shippingAddressLine,x.deliveryLocality,x.deliveryCity,
    x.deliveryDistrict,x.deliveryState,x.deliveryPincode
  ].filter((value:any)=>value!==null&&value!==undefined&&typeof value!=="object"&&String(value).trim());
  return [...new Set(parts.map((value:any)=>String(value).trim()))].join(", ");
};
const getItems=(x:any)=>{
  const raw=Array.isArray(x.items)?x.items:Array.isArray(x.orderItems)?x.orderItems:Array.isArray(x.products)?x.products:Array.isArray(x.lineItems)?x.lineItems:[];
  if(raw.length)return raw;
  const product=firstText(x.productName,x.product?.name,x.product?.productName,x.name,x.productId);
  return product?[{productName:product,quantity:firstText(x.quantity,x.totalQuantity,x.orderedQuantity)}]:[];
};
const getProductSummary=(x:any)=>{
  const items=getItems(x);
  const names=items.map((i:any)=>firstText(i.productName,i.name,i.product?.name,i.product?.productName,i.title,i.productId)).filter(Boolean);
  return names.length?Array.from(new Set(names.map(String))).join(", "):"Product details unavailable";
};
const getQuantitySummary=(x:any)=>{
  const items=getItems(x);
  const total=items.reduce((sum:number,i:any)=>sum+Number(i.quantity??i.orderedQuantity??i.expectedQuantity??i.totalQuantity??0),0);
  const unit=firstText(items.find((i:any)=>i.unit||i.unitName||i.measurementUnit)?.unit,items.find((i:any)=>i.unitName)?.unitName,x.unit,x.unitName);
  if(total>0)return String(total)+(unit?" "+unit:"");
  const fallback=firstText(x.totalQuantity,x.quantity,x.orderedQuantity);
  return fallback!==undefined?String(fallback)+(unit?" "+unit:""):"Quantity not provided";
};
const destinationDistrictName=(x:any)=>{const district=orderDestinationDistrict(x);return district||"District not identified";};
const destinationName=(x:any)=>{const warehouse=firstText(x.destinationWarehouseName,x.destinationWarehouse?.name,x.assignedDestinationWarehouseName,x.consolidationWarehouseName);const district=destinationDistrictName(x);return warehouse?warehouse+" · "+district:district;};
function farmerStage(x:any) {
  const s=norm(x.stage||x.warehouseFulfillmentStage||x.transferStatus||x.status||x.fulfillmentStatus||x.currentStage);
  if(["delivered","completed"].includes(norm(x.orderStatus))||["delivered","completed"].includes(s))return "Delivered";
  if(["destination_warehouse_in_transit","destination_warehouse_transfer_pending","consolidation_in_transit","source_portion_in_transit","hub_handoff_pending","hub_arrived_pending_receipt","in_transit","local_hub_ready"].includes(s))return "In Transfer";
  if(x.qualityApproved===true&&(["consolidated","consolidation_portions_received","destination_warehouse_received","quality_approved","received_transfer","stored","ready_for_dispatch","to_route"].includes(s)||x.physicalReceiptConfirmed))return "To Route";
  return "To Receive";
}
function warehouseStage(x:any) {
  return getWarehouseDispatchStage(x);
}
type DispatchStatus = "Ready for Dispatch" | "Partner Assigned" | "Dispatched / In Transit" | "Arrived at Destination" | "Received at Destination" | "Delivered" | "Not Dispatch Ready";
const destinationLegStatusOfOrder=(order:any)=>destinationLegStatus(order);
const isCurrentDestinationReceipt=(order:any)=>{
  return order.source==="farmer"
    && norm(order.currentWarehouseRole)==="destination"
    && destinationLegStatusOfOrder(order)==="received_at_destination"
    && (
      order.physicalReceiptConfirmed===true
      || Boolean(order.destinationWarehouseReceivedAt)
      || order.qualityCheckRequired===false
    );
};
const dispatchStatusOf=(x:any):DispatchStatus=>{
  // For warehouse orders, a completed packing task is the source of truth for
  // the Packing -> Dispatch handoff. Legacy outgoing rows can carry a stale
  // "dispatched" status without a real dispatch timestamp; honor the task first.
  const packingState=norm(x.packingStatus);
  const hasActualDispatchTimestamp=Boolean(x.dispatchedAt||x.dispatchCompletedAt||x.deliveryStartedAt||x.deliveredAt);
  const readyPackingStates=["packed","packing_completed","packing_complete","quality_approved","qc_passed","ready_for_dispatch","ready_to_dispatch"];
  const statusValues=[x.dispatchStatus,x.orderStatus,x.fulfillmentStatus,x.transferStatus,x.warehouseFulfillmentStage,x.currentStage,x.stage,x.packingStatus,x.status,...transferStatusCandidates(x)].map(norm);
  // Evaluate Local Hub assignment/departure before the generic packing fallback.
  // A packed order can already have a real pickup partner assigned.
  // Use the normalized transfer-leg status for actual warehouse transfers.
  const destinationLegStatus=destinationLegStatusOfOrder(x);
  // Same-district warehouse -> Local Hub is not dispatched until the assigned
  // delivery partner explicitly starts the journey. Legacy outgoing rows may
  // still say "dispatched" from warehouse-side preparation; do not display that
  // stale value as a real departure.
  const isLocalHubTransfer =
    norm(x.destinationFacilityType)==="local_hub" ||
    Boolean(x.localHubId || x.localHubName) ||
    (norm(x.route)==="same_district" && Boolean(x.destinationWarehouseId));
  // Only partner/team identity fields prove an assignment. Transfer
  // lifecycle fields (for example localHubTransferStatus === "assigned")
  // describe the transfer record's stage, not the presence of a partner.
  // Treating that status string as a partner ID caused unrelated orders to
  // appear as Partner Assigned in the warehouse list.
  const partnerAssignmentValues=[
    x.transferTeamUserId,x.transferTeamId,x.assignedPartnerUserId,
    x.assignedDeliveryPartnerId,x.assignedTransferPartnerUserId,
    x.assignedTransferPartnerId,x.deliveryPartnerId,x.localHubTransferAssigned,
  ];
  const hasLocalHubPartner=partnerAssignmentValues.some((value:any)=>
    value===true ||
    (value!==null && value!==undefined &&
      (typeof value==="object" ? Object.keys(value).length>0 : String(value).trim()!=="" &&
       !["false","none","null","undefined","ready_for_dispatch"].includes(String(value).trim().toLowerCase())))
  );
  // Only an explicit Local Hub partner-start event proves physical departure.
  // Generic/stale order or outgoing-stock dispatch timestamps are not sufficient.
  const localHubStartedAt=Boolean(
    x.localHubTransferStartedAt || x.localHubTransfer?.startedAt
  );
  if(statusValues.some(s=>["delivered","completed"].includes(s)))return "Delivered";
  // Receipt completes the inbound warehouse leg. It is the start of route
  // classification here, not a transfer that is still in progress.
  if(isCurrentDestinationReceipt(x))return "Ready for Dispatch";
  // Source-side farmer transfers use the exact per-product receipt and QC result
  // validated by the dispatch endpoint, not a broad parent-order flag.
  if(x.source==="farmer"&&norm(x.route)==="same_district"&&!isCurrentDestinationReceipt(x)&&x.farmerReceiptReadyForTransfer!==true)return "Not Dispatch Ready";
  if(x.source==="farmer"&&norm(x.route)!=="same_district"&&x.currentWarehouseRole==="source"&&x.physicalReceiptConfirmed!==true)return "Not Dispatch Ready";
  if(isLocalHubTransfer){
    const transferStatus=norm(x.transferStatus||x.localHubTransferStatus||x.warehouseFulfillmentStage);
    if(destinationLegStatus==="received_at_destination" || ["received_at_local_hub","local_hub_received","received"].includes(transferStatus))return "Received at Destination";
    if(destinationLegStatus==="arrived_at_destination" || ["hub_arrived_pending_receipt","arrived_at_destination","arrived_at_hub"].includes(transferStatus))return "Arrived at Destination";
    if(hasLocalHubPartner)return localHubStartedAt ? "Dispatched / In Transit" : "Partner Assigned";
    return "Ready for Dispatch";
  }
  if(destinationLegStatus==="received_at_destination")return "Received at Destination";
  if(destinationLegStatus==="awaiting_team_assignment")return "Ready for Dispatch";
  if(destinationLegStatus==="arrived_at_destination")return "Arrived at Destination";
  if(destinationLegStatus==="in_transit")return "Dispatched / In Transit";
  if(destinationLegStatus==="assigned")return "Partner Assigned";
  if(statusValues.some(s=>[
    "arrived",
    "arrived_at_destination",
    "destination_arrived",
    "awaiting_destination_receipt",
    "destination_warehouse_arrived_pending_receipt",
  ].includes(s)))return "Arrived at Destination";
  if(x.source!=="farmer"&&readyPackingStates.includes(packingState)&&!hasActualDispatchTimestamp)return "Ready for Dispatch";
  if(x.source==="farmer"&&x.qualityApproved!==true)return "Not Dispatch Ready";
  // Packing-task state is authoritative for the handoff from Packing to Dispatch.
  // Legacy outgoing rows can retain status="dispatched" even when no dispatch
  // actually happened (for example, a failed stock reservation). Do not let that
  // stale outgoing status hide an order whose verified packing task is ready.
  const assignedFields=[x.deliveryPartnerId,x.deliveryPartner,x.assignedDeliveryPartnerId,x.assignedDeliveryPartner,x.partnerId,x.assignedPartner,x.assignedTeam,x.transferTeam,x.destinationPickupTeam,x.localHubPickupTeam,x.pickupTeam];
  const hasAssignedPartner=assignedFields.some(v=>v!==null&&v!==undefined&&(typeof v==="object"?Object.keys(v).length>0:String(v).trim()!==""));
  if(hasAssignedPartner||statusValues.some(s=>["partner_assigned","delivery_partner_assigned","assigned","team_assigned","transfer_team_assigned","pickup_team_assigned"].includes(s)))return "Partner Assigned";
  const readyStates=["packed","packing_completed","packing_complete","quality_approved","qc_passed","ready_for_dispatch","ready_to_dispatch","to_route","ready_for_transfer","received_transfer","stored","consolidated","consolidation_portions_received"];
  if(statusValues.some(s=>["dispatched","in_transit","out_for_delivery","shipped","dispatch_completed","delivery_in_progress"].includes(s)))return "Dispatched / In Transit";
  if(statusValues.some(s=>readyStates.includes(s))||x.physicalReceiptConfirmed===true)return "Ready for Dispatch";
  return "Not Dispatch Ready";
};
function normalizeFarmer(x:any) {
  const category=classify(x,"farmer");
  const nearbyJobId=x.deliveryJobId||x.deliveryPartnerJobId||x.nearbyDeliveryJobId||null;
  const nearbyPublished=Boolean(nearbyJobId||x.nearbyDeliveryPublishedAt||x.nearbyDeliveryPublished||x.partnerAssignmentOpen);
  const qualityApproved=x.qualityApproved===true || x.qualityCheckRequired===false;
  return {...x,qualityApproved,deliveryJobId:nearbyJobId,nearbyDeliveryPublished:nearbyPublished,id:String(x.id||x._id||x.orderId||x.orderNumber),orderId:String(x.orderId||x.id||x._id||""),orderNumber:readableOrderReference(x,"farmer"),source:"farmer" as Source,route:category,routeDistanceKm:orderRouteDistance(x),stage:farmerStage({...x,qualityApproved}),dispatchStatus:dispatchStatusOf({...x,source:"farmer",qualityApproved,route:category}),destinationGroup:destinationName(x),customerName:getBuyerName(x),district:x.destinationDistrict||x.deliveryDistrict||x.customerDistrict||"Location unavailable",itemSummary:getProductSummary(x),quantitySummary:getQuantitySummary(x),currentStatus:!qualityApproved?"Quality inspection pending":nearbyPublished&&category==="nearby"?"Delivery request published":({assigned:"Transfer team assigned",in_transit:"Transfer in transit",arrived_at_destination:"Arrived at destination warehouse",received_at_destination:"Received at destination warehouse"} as any)[norm(x.destinationTransferStatus)]||x.transferStatus||x.status||x.stage||"Awaiting receipt"};
}
function normalizeWarehouse(x:any) {
  const category=classify(x,"warehouse");
  return {...x,id:String(x.id||x._id||x.orderId||x.orderNumber),orderId:String(x.orderId||x.id||x._id||""),orderNumber:readableOrderReference(x,"warehouse"),source:"warehouse" as Source,route:category,routeDistanceKm:orderRouteDistance(x),stage:warehouseStage(x),dispatchStatus:dispatchStatusOf(x),destinationGroup:destinationName(x),customerName:getBuyerName(x),district:x.destinationDistrict||x.deliveryDistrict||x.customerDistrict||"Location unavailable",itemSummary:getProductSummary(x),quantitySummary:getQuantitySummary(x),currentStatus:x.status||"Ready for route review"};
}

function FarmerLocalHubSelection({
  order,
  hubs,
  loading,
  failed,
  selectedHubId,
  onChange,
  onDispatch,
  disabled,
  pickupTeams,
  selectedPartnerId,
  onPartnerChange,
  onAssignPartner,
}: {
  order: any;
  hubs: any[];
  loading: boolean;
  failed: boolean;
  selectedHubId: string;
  onChange: (hubId: string) => void;
  onDispatch: () => void;
  disabled: boolean;
  pickupTeams: any[];
  selectedPartnerId: string;
  onPartnerChange: (partnerId: string) => void;
  onAssignPartner: () => void;
}) {
  const candidates = localHubCandidatesForOrder(order, hubs);
  const isDestination = norm(order.currentWarehouseRole) === "destination";
  return <section className="mt-2 space-y-2 rounded-xl border border-emerald-200 bg-emerald-50/60 p-3">
    <div>
      <p className="text-xs font-bold text-emerald-950">Destination Local Hub & Pickup Partner</p>
      <p className="mt-0.5 text-[10px] leading-4 text-emerald-800">The Local Hub is selected by the customer's Taluk. Select the pickup partner here; the system creates the transfer and assigns the partner together.</p>
    </div>
    {candidates.length > 0
      ? <p className="rounded-lg border border-emerald-100 bg-white px-2.5 py-2 text-[10px] font-medium text-emerald-800">Taluk match: {candidates.find((hub:any)=>String(hub.id||hub._id)===selectedHubId)?.name||candidates[0].name||candidates[0].warehouseName}</p>
      : <p role="status" className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[10px] text-amber-900">{loading?"Finding the Local Hub registered for this Taluk…":failed?"Could not load Local Hubs. Refresh and try again.":"No active Local Hub is registered for this customer's Taluk in this district."}</p>}
    <label className="block text-[10px] font-semibold text-slate-700" htmlFor={"farmer-local-hub-"+order.id}>Destination Local Hub</label>
    <select id={"farmer-local-hub-"+order.id} aria-label="Destination Local Hub" className="h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-xs" value={selectedHubId} onChange={event=>onChange(event.target.value)} disabled={loading||failed||candidates.length===0}>
      <option value="">{candidates.length?"Select the customer's Taluk Local Hub":"No matching Local Hub available"}</option>
      {candidates.map((hub:any)=><option key={String(hub.id||hub._id)} value={String(hub.id||hub._id)}>{hub.name||hub.warehouseName||"Local Hub"} · {hub.district||"District unavailable"}</option>)}
    </select>
    {order.currentWarehouseRole==="source"&&order.farmerReceiptReadyForTransfer!==true&&<p className="text-[10px] text-amber-900">Complete Incoming Stock receipt and quality approval before assigning a pickup partner.</p>}
    {isDestination
      ? <Button size="sm" className="h-10 w-full bg-emerald-700 font-semibold text-white hover:bg-emerald-800" disabled={disabled||!selectedHubId||candidates.length===0} onClick={onDispatch}><Truck className="mr-2 h-4 w-4"/>Continue same-district route to Local Hub<ArrowRight className="ml-2 h-4 w-4"/></Button>
      : <><label className="block text-[10px] font-semibold text-slate-700" htmlFor={"farmer-local-hub-partner-"+order.id}>Approved Local Hub Pickup Partner</label>
        <select id={"farmer-local-hub-partner-"+order.id} aria-label="Approved Local Hub Pickup Partner" className="h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-xs" value={selectedPartnerId} onChange={event=>onPartnerChange(event.target.value)} disabled={disabled||!selectedHubId||pickupTeams.length===0}>
          <option value="">{pickupTeams.length?"Select approved pickup partner":"No approved pickup partner with sufficient capacity"}</option>
          {pickupTeams.map((team:any)=><option key={team.id} value={team.id}>{team.name} · {team.vehicle} · {team.capacity} kg</option>)}
        </select>
        <Button size="sm" className="h-10 w-full bg-emerald-700 font-semibold text-white hover:bg-emerald-800" disabled={disabled||!selectedHubId||!selectedPartnerId||candidates.length===0} onClick={onAssignPartner}><Truck className="mr-2 h-4 w-4"/>Assign Pickup Partner<ArrowRight className="ml-2 h-4 w-4"/></Button>
      </>}
  </section>;
}

export default function FulfillmentDispatchPage() {
  const [search,setSearch]=useState("");
  const [sourceFilter,setSourceFilter]=useState<"all"|"farmer"|"warehouse">("all");
  const [sortOrder,setSortOrder]=useState<"nearest"|"farthest"|"newest"|"oldest">("nearest");
  const [activeRoute,setActiveRoute]=useState<RouteKey|"all">("all");
  const [activeStage,setActiveStage]=useState<DispatchStatus|"All">("All");
  const [selectedKey,setSelectedKey]=useState("");
  const [expanded,setExpanded]=useState<string[]>([]);
  const [selectedOrders,setSelectedOrders]=useState<Record<string,boolean>>({});
  const [partnerByOrder,setPartnerByOrder]=useState<Record<string,string>>({});
  const [hubByOrder,setHubByOrder]=useState<Record<string,string>>({});
  const [destinationCapacityAcknowledged,setDestinationCapacityAcknowledged]=useState<Record<string,boolean>>({});
  const [transferPreparationOpen,setTransferPreparationOpen]=useState(false);
  const [transferTeamByGroup,setTransferTeamByGroup]=useState<Record<string,string>>({});
  const [b2bDeliveryPartnerByGroup,setB2bDeliveryPartnerByGroup]=useState<Record<string,string>>({});
  const [b2bDeliveryNotesByGroup,setB2bDeliveryNotesByGroup]=useState<Record<string,string>>({});
  const [busy,setBusy]=useState("");
  const [localHubBatchResolution,setLocalHubBatchResolution]=useState<any>(null);
  const [localHubBatchPartnerByGroup,setLocalHubBatchPartnerByGroup]=useState<Record<string,string>>({});
  const [localHubBatchResult,setLocalHubBatchResult]=useState<any>(null);
  const [localHubBatchDialogOpen,setLocalHubBatchDialogOpen]=useState(false);
  const [routeCorrection,setRouteCorrection]=useState<Record<string,{address:string;locality:string;district:string;state:string;pincode:string;sourceDistrict:string}>>({});
  const farmerQuery=useQuery({queryKey:["unifiedFarmerFulfillmentTransfers"],queryFn:()=>api.get("/warehouse/me/farmer-fulfillment-transfers"),refetchInterval:15000});
  const b2bFulfillmentQuery=useQuery({queryKey:["b2b","warehouse-fulfillment"],queryFn:()=>api.get("/b2b/warehouse/fulfillment"),refetchInterval:15000,retry:1});
  const outgoingQuery=useQuery({queryKey:["unifiedWarehouseOutgoing"],queryFn:async()=>{const first=await api.get("/warehouse/me/outgoing",{params:{page:1,limit:100}});const payload=first?.data||first;const pagination=payload?.pagination||{};const pages=Math.min(Number(pagination.totalPages||1),10);const rest=await Promise.all(Array.from({length:Math.max(0,pages-1)},(_,i)=>api.get("/warehouse/me/outgoing",{params:{page:i+2,limit:100}})));return {data:{outgoing:[...(payload?.outgoing||[]),...rest.flatMap((r:any)=>(r?.data||r)?.outgoing||[])],pagination}};},refetchInterval:20000});
  const teamsQuery=useQuery({queryKey:["unifiedFulfillmentPickupTeams"],queryFn:()=>api.get("/warehouse/me/pickup-team/members"),refetchInterval:30000});
  const warehouseDeliveryPartnersQuery=useQuery({queryKey:["warehouseOwnedFinalDeliveryPartners"],queryFn:()=>api.get("/warehouse/me/delivery-partners"),refetchInterval:30000,retry:1});
  const localHubPartnersQuery=useQuery({queryKey:["approvedLocalHubTransferPartners"],queryFn:()=>api.get("/warehouse/me/local-hub-transfer-partners"),refetchInterval:30000});
  const hubsQuery=useQuery({queryKey:["unifiedFulfillmentLocalHubs"],queryFn:()=>api.get("/warehouse/me/local-hubs"),refetchInterval:30000});
  const destinationWarehousesQuery=useQuery({queryKey:["activeDestinationWarehouses"],queryFn:()=>api.get("/warehouse/me/destination-warehouses"),refetchInterval:30000});
  const destinationWarehouses=(destinationWarehousesQuery.data?.data?.warehouses||destinationWarehousesQuery.data?.warehouses||[]).filter((w:any)=>w.isActive&&w.district);
  const consolidationQuery=useQuery({queryKey:["unifiedFarmerConsolidations"],queryFn:()=>api.get("/warehouse/me/farmer-fulfillment-consolidations"),refetchInterval:20000});
  const teams=(teamsQuery.data?.data?.members||[]).map((m:any)=>({id:String(m.deliveryPartnerId||m.id||m._id),name:m.name||m.partnerName||m.firstName||"Delivery partner",vehicle:m.vehicleType||m.vehicle||"Vehicle",vehicleNumber:m.vehicleNumber||m.vehicleRegistrationNumber||m.registrationNumber||"",capacity:Number(m.capacityKg||m.vehicleCapacityKg||m.capacity||m.vehicleCapacity||m.maxCapacityKg||m.maxWeightKg||0)}));
  const localHubPartnerRows=localHubPartnersQuery.data?.data?.partners||localHubPartnersQuery.data?.partners||[];
  const localHubTeams=(Array.isArray(localHubPartnerRows)?localHubPartnerRows:[]).map((partner:any)=>({
    id:String(partner.id||partner.deliveryPartnerId||""),
    name:partner.name||"Delivery partner",
    vehicle:partner.vehicleType||"Vehicle",
    vehicleNumber:partner.vehicleNumber||"",
    capacity:Number(partner.vehicleCapacity||partner.capacityKg||partner.capacity||0),
    isVerified:partner.isVerified===true,
    isAvailable:partner.isAvailable,
    status:partner.status||"",
    profileFound:true,
  })).filter((partner:any)=>Boolean(partner.id));
  const warehouseDeliveryPartners=(warehouseDeliveryPartnersQuery.data?.data?.partners||warehouseDeliveryPartnersQuery.data?.partners||warehouseDeliveryPartnersQuery.data?.data?.data||[]).filter((partner:any)=>partner.status==="approved"&&partner.isAvailable!==false).map((partner:any)=>({id:String(partner.deliveryPartnerId||partner.id||partner._id||""),name:partner.name||partner.partnerName||"Delivery Partner",phone:partner.phone||"",vehicle:partner.vehicleType||partner.vehicle||"Vehicle"})).filter((partner:any)=>Boolean(partner.id));
  const hubs=hubsQuery.data?.data?.hubs||hubsQuery.data?.hubs||[];
  const getRecommendedHub=(order:any)=>recommendedLocalHub(order,hubs);
  const getSelectedHubId=(order:any)=>hubByOrder[order.id]||String(getRecommendedHub(order)?.id||getRecommendedHub(order)?._id||"");
  const orderQuantity=(order:any)=>Number(order.totalQuantity||order.quantity||order.items?.reduce((sum:number,item:any)=>sum+Number(item.quantity||item.expectedQuantity||0),0)||0);
  const teamCanCarry=(team:any,order:any)=>orderQuantity(order)>0&&Number(team?.capacity||0)>=orderQuantity(order);
  const consolidationRows=consolidationQuery.data?.data?.consolidations||consolidationQuery.data?.consolidations||[];
  const farmerRows=farmerQuery.data?.data?.transfers||farmerQuery.data?.transfers||[];
  const outgoingRows=outgoingQuery.data?.data?.outgoing||[];
  const b2bFulfillmentOrders=(b2bFulfillmentQuery.data?.data?.orders||b2bFulfillmentQuery.data?.orders||[])
    .filter((order:any)=>{
      // This feed is dedicated to b2b_orders, but require an actual business
      // buyer identity and a stable business/RFQ order reference before display.
      const buyerId=String(order.businessUserId||"").trim();
      const businessIdentity=String(
        order.businessProfileId||order.businessInfo?.businessName||order.businessName||""
      ).trim();
      const orderReference=String(order.rfqId||order.rfqNumber||order.orderNumber||order.id||order._id||"").trim();
      return /^[a-f0-9]{24}$/i.test(buyerId)&&Boolean(businessIdentity)&&Boolean(orderReference);
    })
    .map((order:any)=>({...order,id:String(order.id||order._id||"")}));
  const b2bBusinessDeliveryGroups=useMemo(()=>{
    const grouped=new Map<string,any[]>();
    for(const order of b2bFulfillmentOrders){
      const status=norm(order.status);
      const route=norm(order.fulfillmentRoute||order.deliveryType);
      const fulfillmentStage=norm(order.warehouseFulfillmentStage||order.currentStage);
      const consolidationStatus=norm(order.consolidationStatus);
      const consolidationCompleted=Boolean(order.consolidationCompletedAt||order.consolidatedAt)
        || ["consolidated","completed"].includes(consolidationStatus)
        || ["consolidated","ready_for_business_delivery"].includes(fulfillmentStage)
        || ["consolidated","ready_for_business_delivery"].includes(status);
      const isFinalDeliveryInTransit=["in_transit","delivery_in_transit","final_delivery_in_transit"].includes(status)
        && Boolean(order.finalDeliveryPartner||order.finalDeliveryAssignedAt);
      const destinationReceived=[
        "destination_warehouse_received","destination_received","received_at_destination",
        "consolidated","ready_for_business_delivery",
      ].includes(status)
        || Boolean(order.destinationReceivedAt||order.destinationWarehouseReceivedAt)
        || (route==="long_distance"&&consolidationCompleted&&Boolean(order.destinationWarehouseId));
      const directWarehouseReady=status==="warehouse_received"
        && ["nearby_single_farmer","nearby_multi_farmer"].includes(route)
        && norm(order.warehouseQualityCheck||order.qualityCheck)==="passed";
      const destinationQualityPassed=norm(order.destinationQualityCheck)==="passed";
      const requiresConsolidation=(route==="long_distance"||route==="nearby_multi_farmer")
        && Number(order.b2bFarmerCount||1)>1;
      const readyForFinalDelivery=(
        (destinationReceived&&destinationQualityPassed)||directWarehouseReady
      )&&(!requiresConsolidation||consolidationCompleted);
      if(!readyForFinalDelivery&&!isFinalDeliveryInTransit)continue;
      const buyerId=String(order.businessUserId||order.businessInfo?.id||order.businessId||"");
      const rfqId=String(order.rfqId||order.rfqNumber||order.orderNumber||order.id);
      const destinationId=String(order.destinationWarehouseId||order.sourceWarehouseId||order.warehouseId||"");
      const deliveryDate=String(order.scheduledDeliveryDate||order.deliveryDeadline||order.requiredDate||"").slice(0,10);
      const key=[buyerId,rfqId,destinationId,deliveryDate].join("|");
      grouped.set(key,[...(grouped.get(key)||[]),{...order,readyForFinalDelivery:readyForFinalDelivery&&!isFinalDeliveryInTransit,isFinalDeliveryInTransit}]);
    }
    return [...grouped.entries()].map(([key,rows])=>{
      const sorted=rows.slice().sort((a:any,b:any)=>String(a.orderNumber||a.id).localeCompare(String(b.orderNumber||b.id)));
      const first=sorted[0];
      const readyOrders=sorted.filter((row:any)=>row.readyForFinalDelivery);
      const inTransitOrders=sorted.filter((row:any)=>row.isFinalDeliveryInTransit);
      const totalQuantity=sorted.reduce((sum:number,row:any)=>sum+Number(row.packedQuantityKg||row.destinationReceivedQuantityKg||row.quantityKg||row.quantity||0),0);
      const pendingQuantity=readyOrders.reduce((sum:number,row:any)=>sum+Number(row.packedQuantityKg||row.destinationReceivedQuantityKg||row.quantityKg||row.quantity||0),0);
      const products=[...new Set(sorted.map((row:any)=>row.productName||row.items?.[0]?.productName).filter(Boolean))];
      return {
        key,
        buyerName:first.businessInfo?.businessName||first.businessName||first.buyerName||"Business buyer",
        rfqReference:first.rfqNumber||first.rfqId||"RFQ reference unavailable",
        destinationWarehouseName:first.destinationWarehouseName||first.sourceWarehouseName||first.currentWarehouseName||"Current warehouse",
        deliveryAddress:getDeliveryAddress(first)||"Delivery address not recorded",
        deliveryDeadline:first.deliveryDeadline||first.requiredDate||first.scheduledDeliveryDate||null,
        deliveryTimeSlot:first.deliveryTimeSlot||first.timeSlot||"",
        orders:sorted,
        readyOrders,
        inTransitOrders,
        totalQuantity,
        pendingQuantity,
        products,
        alreadyAssignedPartner:inTransitOrders[0]?.finalDeliveryPartnerName||inTransitOrders[0]?.finalDeliveryPartner||"",
      };
    }).sort((a:any,b:any)=>String(a.deliveryDeadline||"").localeCompare(String(b.deliveryDeadline||"")));
  },[b2bFulfillmentOrders]);
  const orders=useMemo(()=>{const farmer=farmerRows.filter((row:any)=>!isBusinessFulfillmentOrder(row)).map((row:any)=>{const detail=consolidationRows.find((x:any)=>String(x.orderId||x.requestId||"")===String(row.orderId||row.id||""));return normalizeFarmer({...row,...(detail?{consolidationLegs:detail.consolidationLegs||[],consolidationStatus:detail.consolidationStatus||row.consolidationStatus,allConsolidationLegsReceived:detail.allConsolidationLegsReceived,canDispatchToConsolidation:detail.canDispatchToConsolidation,isConsolidationWarehouse:detail.isConsolidationWarehouse,productPortions:detail.productPortions||row.productPortions,consolidation:detail.consolidation||row.consolidation}: {})});});const grouped=new Map<string,any>();for(const line of outgoingRows){if(isBusinessFulfillmentOrder(line)||isFarmerFulfillmentOrder(line))continue;// Farmer-packed rows are owned by the dedicated transfer feed; outgoing copies are not dispatch orders.
// Prefer the human order number because legacy outgoing rows can carry
// different row/order references for the same customer order.
const key=String(line.orderNumber||line.orderId||line.id);const outgoingId=String(line.id||line._id||"");const canonicalOrderId=[line.customerOrderId,line.orderMongoId,line.order?._id,line.order?.id,line.orderId].map((value:any)=>String(value||"").trim()).find(isDatabaseId)||String(line.orderId||line.customerOrderId||key);const existing=grouped.get(key);const orderItems=Array.isArray(line.items)&&line.items.length?line.items.map((item:any)=>({...item,quantity:Number(item.quantity??item.expectedQuantity??0)})):[{productId:line.productId,variantId:line.variantId,productName:line.productName||line.name||"Product",quantity:Number(line.quantity||0),unit:line.unit}];if(!existing){grouped.set(key,{...line,id:outgoingId||key,orderId:canonicalOrderId,outgoingIds:outgoingId?[outgoingId]:[],outgoingTransferStatuses:transferStatusCandidates(line),items:orderItems,totalQuantity:orderItems.reduce((sum:number,item:any)=>sum+Number(item.quantity||0),0)});}else{existing.outgoingTransferStatuses=[...new Set([...(existing.outgoingTransferStatuses||[]),...transferStatusCandidates(line)])];if(outgoingId&&!existing.outgoingIds.includes(outgoingId))existing.outgoingIds.push(outgoingId);if(!existing.orderId||isDatabaseId(canonicalOrderId))existing.orderId=canonicalOrderId;if((!existing.items||!existing.items.length)&&orderItems.length){existing.items=orderItems;existing.totalQuantity=orderItems.reduce((sum:number,item:any)=>sum+Number(item.quantity||0),0);}const packingRank=(v:any)=>({ready_for_dispatch:3,ready_to_dispatch:3,packed:2,packing_completed:2,dispatched:1}[norm(v)]||0);if(packingRank(line.packingStatus)>packingRank(existing.packingStatus)){existing.packingStatus=line.packingStatus;existing.dispatchedAt=line.dispatchedAt;}}}const warehouse=[...grouped.values()].map((x:any)=>normalizeWarehouse({...x,id:x.id,orderId:x.orderId,items:x.items,quantity:x.totalQuantity,totalQuantity:x.totalQuantity}));// A customer order may appear in both the farmer-transfer feed and outgoing-stock feed.
  // Render one canonical row per customer order; prefer the warehouse outgoing row
  // because it owns the dispatch actions, while preserving farmer-only transfer rows.
  const canonical=new Map<string,any>();
  for(const row of farmer){
    const key=String(row.orderNumber||row.orderId||row.id);
    if(!canonical.has(key))canonical.set(key,row);
  }
  for(const row of warehouse){
    const key=String(row.orderNumber||row.orderId||row.id);
    const existing=canonical.get(key);
    if(!existing){canonical.set(key,row);continue;}
    // Farmer-transfer and outgoing-stock feeds can contain two snapshots of
    // the same order. The outgoing snapshot is sometimes older/partial and
    // must not overwrite a complete checkout address from the transfer feed.
    const existingHasAddress=hasCompleteDeliveryAddress(existing);
    const rowHasAddress=hasCompleteDeliveryAddress(row);
    const addressOwner=rowHasAddress?row:existingHasAddress?existing:null;
    const merged={...existing,...row,source:"warehouse"};
    if(addressOwner){
      for(const field of ["deliveryAddress","shippingAddress","customerAddress","deliveryContact","deliveryAddressLine","shippingAddressLine","deliveryLocality","deliveryArea","deliveryVillage","deliveryTown","deliveryCity","deliveryDistrict","deliveryDistrictName","customerDistrict","destinationDistrict","deliveryState","deliveryPincode","deliveryPinCode","deliveryPostalCode","postalCode"]){
        if(addressOwner[field]!==undefined&&addressOwner[field]!==null&&addressOwner[field]!=="")merged[field]=addressOwner[field];
      }
    }
    // Recompute from the merged, address-complete record instead of retaining
    // a routeReview value calculated from the stale duplicate snapshot.
    const routeInput={...merged,routeCategory:undefined,farmerFulfillmentRouteType:undefined,warehouseRouteCategory:undefined};
    merged.route=classify(routeInput,"warehouse");
    merged.routeDistanceKm=orderRouteDistance(merged);
    canonical.set(key,merged);
  }
  const b2bRows=b2bBusinessDeliveryGroups.map((group:any)=>{
    const first=group.orders[0]||{};
    const ready=group.readyOrders.length>0;
    const productDetails=group.orders.map((order:any)=>{
      const product=order.productName||order.items?.[0]?.productName||"Produce";
      const quantity=Number(order.packedQuantityKg||order.destinationReceivedQuantityKg||order.quantityKg||order.quantity||0);
      return product+" "+quantity+" kg";
    });
    const originalOrders=group.orders.map((order:any)=>order.orderNumber||order.id).filter(Boolean);
    return {
      id:"b2b-group:"+group.key,
      orderId:"",
      orderNumber:group.rfqReference&&group.rfqReference!=="RFQ reference unavailable"?group.rfqReference:"B2B · "+originalOrders.join(", "),
      source:"warehouse" as Source,
      route:"business_delivery" as RouteKey,
      routeDistanceKm:orderRouteDistance(first),
      stage:ready?"To Dispatch":"In Transfer",
      dispatchStatus:ready?"Ready for Dispatch":"Dispatched / In Transit",
      customerName:group.buyerName,
      district:first.deliveryDistrict||first.destinationDistrict||first.deliveryAddress?.district||first.shippingAddress?.district||orderDestinationDistrict(first)||"District not recorded",
      destinationGroup:group.destinationWarehouseName,
      itemSummary:productDetails.join(" · "),
      quantitySummary:Number(group.totalQuantity||0).toLocaleString("en-IN")+" kg",
      deliveryAddress:first.deliveryAddress||first.shippingAddress||group.deliveryAddress,
      deliveryDeadline:group.deliveryDeadline,
      deliveryTimeSlot:group.deliveryTimeSlot,
      createdAt:first.createdAt||first.updatedAt||null,
      currentStatus:ready?"Consolidated · Ready for final business delivery":"Final delivery in transit",
      isB2BDeliveryGroup:true,
      b2bDeliveryGroup:group,
      originalOrderNumbers:originalOrders,
    };
  });
  return [...canonical.values(),...b2bRows];  },[farmerRows,outgoingRows,consolidationRows,b2bBusinessDeliveryGroups]);
  const handledOrderIdsRef=useRef("");
  useEffect(()=>{
    const requestedIds=new URLSearchParams(window.location.search).get("orderIds");
    if(!requestedIds||farmerQuery.isLoading||outgoingQuery.isLoading||farmerQuery.isError||outgoingQuery.isError)return;
    const ids=Array.from(new Set(requestedIds.split(",").map((id)=>id.trim()).filter(Boolean)));
    const requestKey=ids.slice().sort().join(",");
    if(!requestKey||handledOrderIdsRef.current===requestKey)return;
    handledOrderIdsRef.current=requestKey;
    const matches=orders.filter((order:any)=>ids.includes(String(order.orderId||""))||ids.includes(String(order.id||""))||ids.includes(String(order.orderNumber||"")));
    if(!matches.length){
      toast.error("Receipt was confirmed, but the order is missing from the dispatch feed. Refresh the warehouse queue and check the transfer record.");
      return;
    }
    setSelectedOrders(Object.fromEntries(matches.map((order:any)=>[order.source+":"+order.id,true])));
    setSelectedKey(matches.length===1?matches[0].source+":"+matches[0].id:"");
    if(matches.every((order:any)=>order.route===matches[0].route))setActiveRoute(matches[0].route);
    setActiveStage("All");
  },[orders,farmerQuery.isLoading,farmerQuery.isError,outgoingQuery.isLoading,outgoingQuery.isError]);
  const filtered=useMemo(()=>{
    const q=search.trim().toLowerCase();
    return orders.filter((o:any)=>(activeRoute==="all"||o.route===activeRoute)&&(activeStage==="All"||o.dispatchStatus===activeStage)&&(sourceFilter==="all"||o.source===sourceFilter)&&(!q||[o.orderNumber,o.customerName,o.district,o.destinationGroup,o.itemSummary,o.currentStatus].some(v=>String(v||"").toLowerCase().includes(q)))).sort((a:any,b:any)=>{
      const at=new Date(a.createdAt||a.orderDate||a.placedAt||0).getTime()||0;
      const bt=new Date(b.createdAt||b.orderDate||b.placedAt||0).getTime()||0;
      if(sortOrder==="nearest"||sortOrder==="farthest"){
        const ad=a.routeDistanceKm==null||a.routeDistanceKm===""?null:Number(a.routeDistanceKm);
        const bd=b.routeDistanceKm==null||b.routeDistanceKm===""?null:Number(b.routeDistanceKm);
        const aValid=ad!==null&&Number.isFinite(ad),bValid=bd!==null&&Number.isFinite(bd);
        if(aValid!==bValid)return aValid?-1:1;
        if(aValid&&bValid&&ad!==bd)return sortOrder==="nearest"?ad-bd:bd-ad;
      }
      return sortOrder==="oldest"?at-bt:bt-at;
    });
  },[orders,search,activeRoute,activeStage,sourceFilter,sortOrder,destinationWarehouses]);
  const selected=orders.find((o:any)=>o.source+":"+o.id===selectedKey)||filtered[0]||null;
  const routeCounts=Object.fromEntries(ROUTES.map(r=>[r.key,orders.filter((o:any)=>o.route===r.key).length])) as Record<RouteKey,number>;
  const stageNames=["To Receive","To Route","In Transfer","To Dispatch","Delivered"];
  const stageCounts=Object.fromEntries(stageNames.map(s=>[s,orders.filter((o:any)=>o.stage===s).length])) as Record<string,number>;
  const dispatchFilterNames=["Ready for Dispatch","Partner Assigned","Dispatched / In Transit","Arrived at Destination","Received at Destination","Delivered"] as const;
  // Counts in the status cards follow route, source and search filters. Keep activeStage
  // out of this scope so users can still compare and switch to the other statuses.
  const orderSectionBase=useMemo(()=>{const q=search.trim().toLowerCase();return orders.filter((o:any)=>(activeRoute==="all"||o.route===activeRoute)&&(sourceFilter==="all"||o.source===sourceFilter)&&(!q||[o.orderNumber,o.customerName,o.district,o.destinationGroup,o.itemSummary,o.currentStatus].some(v=>String(v||"").toLowerCase().includes(q))));},[orders,activeRoute,sourceFilter,search]);
  const dispatchCounts=Object.fromEntries(dispatchFilterNames.map(s=>[s,orderSectionBase.filter((o:any)=>o.dispatchStatus===s).length])) as Record<string,number>;
  // Source tabs follow route, status and search filters, but exclude sourceFilter itself.
  const sourceSectionBase=useMemo(()=>{const q=search.trim().toLowerCase();return orders.filter((o:any)=>(activeRoute==="all"||o.route===activeRoute)&&(activeStage==="All"||o.dispatchStatus===activeStage)&&(!q||[o.orderNumber,o.customerName,o.district,o.destinationGroup,o.itemSummary,o.currentStatus].some(v=>String(v||"").toLowerCase().includes(q))));},[orders,activeRoute,activeStage,search]);
  const groups=useMemo(()=>{const m=new Map<string,any[]>();filtered.forEach((o:any)=>m.set(o.destinationGroup,[...(m.get(o.destinationGroup)||[]),o]));return [...m.entries()].sort((a,b)=>a[0].localeCompare(b[0]));},[filtered]);
  const refresh=()=>Promise.all([farmerQuery.refetch(),outgoingQuery.refetch(),teamsQuery.refetch(),hubsQuery.refetch(),consolidationQuery.refetch(),destinationWarehousesQuery.refetch(),b2bFulfillmentQuery.refetch()]);
  const toggleGroup=(name:string)=>setExpanded(v=>v.includes(name)?v.filter(x=>x!==name):[...v,name]);
  const setWorking=(key:string)=>setBusy(key);
  const act=async(order:any,action:string)=>{
    const id=order.id;
    try {
      setWorking(id+action);
      if(order.isB2BDeliveryGroup) {
        if(action!=="dispatch-b2b")throw new Error("Use the B2B final-delivery assignment action for this consolidated business order.");
        await dispatchB2BBusinessDelivery(order.b2bDeliveryGroup);
      } else if(order.source==="farmer"){
        if(action==="recover") await api.post("/warehouse/me/farmer-fulfillment/"+id+"/recover-source-warehouse");
        else if(action==="nearby") {
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/publish-nearby-delivery");
        } else if(action==="same") {
          const hubId=getSelectedHubId(order);
          if(!hubId)throw new Error("Select the active Local Hub registered for this customer's Taluk.");
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/dispatch-to-local-hub",undefined,{params:{hubId}});
        } else if(action==="assign-hub-team") {
          const partner=partnerByOrder[id];if(!partner)throw new Error("Select an approved local-hub pickup team first");
          const team=teams.find((t:any)=>t.id===partner);if(!teamCanCarry(team,order))throw new Error("Select a pickup team with sufficient vehicle capacity.");
          // Ensure the transfer manifest and assign the pickup partner in one
          // user action. Manifest creation alone is not a partner assignment.
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/dispatch-to-local-hub",undefined,{params:{hubId:getSelectedHubId(order)}});
          await api.put("/warehouse/me/farmer-fulfillment/"+id+"/assign-local-hub-pickup-team",undefined,{params:{deliveryPartnerId:partner}});
        }
        else if(action==="destination") {
          let result:any;
          if(!order.destinationWarehouseId) result=await api.post("/warehouse/me/farmer-fulfillment/"+id+"/assign-destination-warehouse");
          if(result?.data?.destinationWarehouseCapacityOverrideRequired||order.destinationWarehouseCapacityOverrideRequired){
            if(!destinationCapacityAcknowledged[id])throw new Error(result?.message||"Confirm destination warehouse capacity in the Operations panel before dispatch.");
          }
          // The backend requires a transfer manifest before it accepts team assignment.
          // This creates/ensures the manifest; the assigned partner starts the actual trip.
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/dispatch-to-destination");
        } else if(action==="assign-transfer") {
          const partner=partnerByOrder[id];if(!partner)throw new Error("Select an approved transfer team first");
          const team=teams.find((t:any)=>t.id===partner);if(!teamCanCarry(team,order))throw new Error("Select a transfer team with sufficient vehicle capacity.");
          // Ensure the backend transfer leg exists before assigning its pickup team.
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/dispatch-to-destination");
          await api.put("/warehouse/me/farmer-fulfillment/"+id+"/assign-destination-pickup-team",undefined,{params:{deliveryPartnerId:partner}});
        } else if(action==="destination-receive") await api.post("/warehouse/me/farmer-fulfillment/"+id+"/receive-at-destination");
        else if(action==="hub-handoff") {if(order.route==="inter_district")throw new Error("Inter-District orders must never be handed off to a Local Hub.");const hubId=getSelectedHubId(order);if(!hubId)throw new Error("Select the active Local Hub registered for this customer's Taluk.");await api.post("/warehouse/me/farmer-fulfillment/"+id+"/handoff-local-hub",undefined,{params:{hubId}});}
        else if(action==="hub-receive") await api.post("/warehouse/me/farmer-fulfillment/"+id+"/receive-local-hub");
        else if(action==="consolidation-dispatch") await api.post("/warehouse/me/farmer-fulfillment/"+id+"/dispatch-to-consolidation");
        else if(action==="consolidation-receive") {
          const legs=(order.consolidationLegs||[]).filter((leg:any)=>leg.status==="in_transit"&&String(leg.destinationWarehouseId||"")===String(order.consolidationWarehouseId||"")).map((leg:any)=>leg.id).filter(Boolean);
          if(!legs.length)throw new Error("There are no in-transit consolidation portions to receive");
          await api.post("/warehouse/me/farmer-fulfillment/"+id+"/receive-at-consolidation",undefined,{params:{legIds:legs}});
        }
        else if(action==="consolidation-complete") await api.post("/warehouse/me/farmer-fulfillment/"+id+"/complete-consolidation");
        else if(action==="consolidation-handoff") {const hubId=getSelectedHubId(order);if(!hubId)throw new Error("Select the active Local Hub registered for this customer's Taluk.");await api.post("/warehouse/me/farmer-fulfillment/"+id+"/handoff-local-hub",undefined,{params:{hubId}});}
      } else {
        if(!order.orderId) throw new Error("Customer order reference is missing");
        const check=await api.get("/warehouse/me/orders/"+order.orderId+"/fulfillment-check");
        const audit=check?.data||check;
        if(!audit?.readyForDispatch) throw new Error("Packing verification is incomplete. Complete Order Packing first.");
        if(action==="nearby") {
          await api.post("/warehouse/me/outgoing/"+id+"/delivery-route",{route:"nearby",radius:order.nearbyThresholdKm??15});
        } else if(action==="same") {
          const chosenHub=getSelectedHubId(order);
          if(!chosenHub) throw new Error("No active local hub could be matched to this delivery address. Verify the customer's delivery address and local-hub coverage.");
          const result=await api.post("/warehouse/me/local-hubs/"+chosenHub+"/orders/"+order.orderId+"/dispatch",{});
          toast.success(result?.message||result?.data?.message||"Warehouse dispatch to local hub created. Waiting for hub receipt.");
        } else if(action==="destination") await api.post("/warehouse/me/outgoing/"+id+"/inter-district-dispatch");
        else throw new Error("This order needs route review or consolidation.");
      }
      toast.success("Order action completed");
      await refresh();
    } catch(e:any) {toast.error(e?.message||"Unable to process this order");}
    finally {setWorking("");}
  };
  const destinationWarehouseMatches=(o:any)=>{const district=orderDestinationDistrict(o);if(!district)return [];return destinationWarehouses.filter((w:any)=>normDistrict(w.district)===district);};
  const hasExactlyOneDestinationWarehouse=(o:any)=>o.route!=="inter_district"||destinationWarehouseMatches(o).length===1;
  const isSelectableForOperations=(o:any)=>{
    if(o.isB2BDeliveryGroup)return Boolean(o.b2bDeliveryGroup?.readyOrders?.length)&&o.dispatchStatus==="Ready for Dispatch";
    const legStatus=destinationLegStatus(o);
    const destinationReceipt=isCurrentDestinationReceipt(o);
    const alreadyProgressed=["in_transit","arrived_at_destination","assigned"].includes(legStatus)
      || (legStatus==="received_at_destination"&&!destinationReceipt)
      || transferStatusCandidates(o).some((state:string)=>
        ["destination_warehouse_transfer_assigned","partner_assigned","assigned","team_assigned","in_transit","destination_warehouse_transfer_in_transit","arrived_at_destination","destination_warehouse_arrived_pending_receipt"].includes(state)
        || (!destinationReceipt&&["destination_warehouse_received","received_at_destination"].includes(state))
      );
    if(o.source==="farmer"&&o.qualityApproved!==true)return false;
    if(o.source==="farmer"&&o.route==="same_district"&&!destinationReceipt&&o.farmerReceiptReadyForTransfer!==true)return false;
    if(o.source==="farmer"&&o.route!=="same_district"&&!destinationReceipt&&o.currentWarehouseRole==="source"&&o.physicalReceiptConfirmed!==true)return false;
    if(o.source==="farmer"&&o.route==="inter_district")return o.physicalReceiptConfirmed===true&&!destinationReceipt&&!alreadyProgressed&&o.dispatchStatus!=="Delivered"&&!["delivered","completed"].includes(norm(o.orderStatus))&&o.dispatchStatus==="Ready for Dispatch";
    return isBulkEligible(o)&&!alreadyProgressed;
  };
  const isBulkEligible=(o:any)=>{
    if(o.isB2BDeliveryGroup)return Boolean(o.b2bDeliveryGroup?.readyOrders?.length)&&o.dispatchStatus==="Ready for Dispatch";
    const legStatus=destinationLegStatus(o);
    const destinationReceipt=isCurrentDestinationReceipt(o);
    const alreadyProgressed=["assigned","in_transit","arrived_at_destination"].includes(legStatus)
      || (legStatus==="received_at_destination"&&!destinationReceipt)
      || transferStatusCandidates(o).some((state:string)=>
        ["assigned","partner_assigned","team_assigned","destination_warehouse_transfer_assigned","in_transit","destination_warehouse_transfer_in_transit","arrived_at_destination","destination_warehouse_arrived_pending_receipt"].includes(state)
        || (!destinationReceipt&&["received_at_destination","destination_warehouse_received"].includes(state))
      );
    return !(o.source==="farmer"&&o.route==="inter_district")&&o.dispatchStatus==="Ready for Dispatch"&&!alreadyProgressed&&(o.source!=="farmer"||o.qualityApproved===true)&&(o.source!=="farmer"||o.route!=="same_district"||destinationReceipt||o.farmerReceiptReadyForTransfer===true)&&!["assigned","in_transit","arrived_at_hub","received"].includes(norm(o.localHubTransferStatus))&&hasExactlyOneDestinationWarehouse(o)&&((o.source==="farmer"&&Boolean(o.farmerReceiptReadyForTransfer||destinationReceipt)&&(Boolean(o.physicalReceiptConfirmed||o.destinationWarehouseReceivedAt||norm(o.transferStatus)==="destination_warehouse_received"||legStatus==="received_at_destination"))&&(["nearby","same_district","inter_district"].includes(o.route)||(o.route==="multi_warehouse"&&Boolean(o.canDispatchToConsolidation))))||(o.source==="warehouse"&&["nearby","same_district","inter_district"].includes(o.route)));
  };
  const allEligibleDispatchOrders=orders.filter(isBulkEligible);
  const selectedDispatchOrders=orders.filter((o:any)=>selectedOrders[o.source+":"+o.id]);
  const eligibleSelectedDispatchOrders=selectedDispatchOrders.filter(isSelectableForOperations);
  const blockedSelectedDispatchOrders=selectedDispatchOrders.filter((o:any)=>!isSelectableForOperations(o));
  const visibleEligibleDispatchOrders=filtered.filter(isSelectableForOperations);
  const selectedInterDistrictOrders=eligibleSelectedDispatchOrders.filter((o:any)=>o.route==="inter_district");
  const isMultiSameDistrictSelection=selectedDispatchOrders.length>1&&eligibleSelectedDispatchOrders.length===selectedDispatchOrders.length&&selectedDispatchOrders.every((o:any)=>!o.isB2BDeliveryGroup&&o.route==="same_district");
  const currentLocalHubBatchOrderIds=selectedDispatchOrders.map((o:any)=>String(o.orderId||o.id||"")).sort();
  const localHubBatchMatchesSelection=Boolean(
    localHubBatchResolution?.requestedOrderIds
    && localHubBatchResolution.requestedOrderIds.slice().sort().join("|")===currentLocalHubBatchOrderIds.join("|")
  );
  const localHubBatchGroups=localHubBatchMatchesSelection?(localHubBatchResolution.groups||[]):[];
  const localHubBatchUnresolved=localHubBatchMatchesSelection?(localHubBatchResolution.unresolvedOrders||[]):[];
  const localHubBatchMatchedCount=localHubBatchGroups.reduce((sum:number,group:any)=>sum+(group.orders||[]).length,0);
  const localHubBatchFullyResolved=localHubBatchMatchesSelection&&localHubBatchGroups.length>0&&localHubBatchUnresolved.length===0&&localHubBatchMatchedCount===selectedDispatchOrders.length;
  const localHubBatchPartnerAllocatedQuantity=(partnerId:string,excludingHubId?:string)=>localHubBatchGroups.reduce((sum:number,group:any)=>{
    const hubId=String(group.hubId||"");
    return hubId!==String(excludingHubId||"")&&String(localHubBatchPartnerByGroup[hubId]||"")===partnerId
      ?sum+Number(group.totalQuantity||0):sum;
  },0);
  const localHubBatchTeamCanCarryGroup=(team:any,group:any)=>{
    const alreadyAllocated=localHubBatchPartnerAllocatedQuantity(String(team.id||""),String(group.hubId||""));
    return Number(team.capacity||0)>0
      && Number(team.capacity||0)>=alreadyAllocated+Number(group.totalQuantity||0);
  };
  const localHubBatchEligibleTeams=(group:any)=>localHubTeams.filter((team:any)=>localHubBatchTeamCanCarryGroup(team,group));
  const localHubBatchPartnersComplete=localHubBatchFullyResolved&&localHubBatchGroups.every((group:any)=>{
    const teamId=localHubBatchPartnerByGroup[String(group.hubId)];
    const team=localHubTeams.find((item:any)=>item.id===teamId);
    return Boolean(team&&localHubBatchTeamCanCarryGroup(team,group));
  });
  const localHubBatchAuthorizedCount=(localHubBatchResult?.successfulGroups||[]).reduce((sum:number,group:any)=>sum+Number(group.authorizedOrderCount||0),0);
  const localHubBatchFullyAuthorized=Boolean(
    localHubBatchResult
    && (localHubBatchResult.failures||[]).length===0
    && localHubBatchAuthorizedCount===localHubBatchMatchedCount
    && localHubBatchMatchedCount===selectedDispatchOrders.length
  );
  const openTransferPartnerAssignment=(ordersToAssign:any[])=>{
    const eligibleOrders=ordersToAssign.filter(isSelectableForOperations);
    if(!eligibleOrders.length){
      clearSelectedOrders();
      toast("These transfers are already assigned, in transit, or arrived. Refresh the queue before continuing.",{icon:"ℹ️"});
      return;
    }
    setSelectedOrders(Object.fromEntries(eligibleOrders.map((order:any)=>[order.source+":"+order.id,true])));
    if(eligibleOrders.length===1)setSelectedKey(eligibleOrders[0].source+":"+eligibleOrders[0].id);
    setTransferTeamByGroup({});
    setTransferPreparationOpen(true);
  };
  const transferPreparationGroups=useMemo(()=>{
    const grouped=new Map<string,{name:string;items:any[]}>();
    selectedInterDistrictOrders.forEach((o:any)=>{
      // Customer delivery district is the grouping key. A stale destination
      // warehouse ID must never merge orders for different districts.
      const district=destinationDistrictName(o);
      const normalizedDistrict=normDistrict(district);
      const key=normalizedDistrict&&district!=="District not identified"?"district:"+normalizedDistrict:"order:"+String(o.id);
      const matches=destinationWarehouses.filter((w:any)=>normDistrict(w.district)===normalizedDistrict);
      const warehouse=matches.length===1?matches[0]:null;
      const name=warehouse?warehouse.name+" · "+warehouse.district:(matches.length>1?"Multiple active warehouses · "+district:"There is no warehouse for this order · "+district);
      const existing=grouped.get(key);
      if(existing) existing.items.push(o); else grouped.set(key,{name,items:[o]});
    });
    return [...grouped.entries()].map(([key,group])=>({key,name:group.name,items:group.items,quantity:group.items.reduce((sum:number,o:any)=>sum+orderQuantity(o),0),warehouse:destinationWarehouses.find((w:any)=>normDistrict(w.district)===normDistrict(group.items[0] ? orderDestinationDistrict(group.items[0]) : ""))||null,warehouseMatchCount:destinationWarehouses.filter((w:any)=>normDistrict(w.district)===normDistrict(group.items[0] ? orderDestinationDistrict(group.items[0]) : "")).length}));
  },[selectedInterDistrictOrders,destinationWarehouses]);
  const assignableTransferGroups=transferPreparationGroups.filter((group:any)=>group.warehouseMatchCount===1&&group.warehouse);
  const assignableTransferOrders=assignableTransferGroups.flatMap((group:any)=>group.items);
  const unassignableTransferGroups=transferPreparationGroups.filter((group:any)=>group.warehouseMatchCount!==1||!group.warehouse);
  const assignSelectedTransferTeams=async()=>{
    if(!selectedInterDistrictOrders.length){toast.error("Select inter-district orders that still need a transfer partner");return;}
    if(destinationWarehousesQuery.isLoading){toast.error("Wait while active destination warehouses are loaded");return;}
    if(!assignableTransferGroups.length){toast.error("No selected orders have exactly one active destination warehouse. Configure the warehouse before assigning partners.");return;}
    for(const group of assignableTransferGroups){
      const teamId=transferTeamByGroup[group.key];
      if(!teamId){toast.error("Choose a transfer pickup team for "+group.name);return;}
      const team=teams.find((t:any)=>t.id===teamId);
      if(!team||Number(team.capacity||0)<group.quantity){toast.error("Selected team does not have enough capacity for "+group.name);return;}
    }
    setWorking("assign-transfer-groups");
    let assigned=0;let dispatched=0;const errors:string[]=[];
    const skipped:string[]=unassignableTransferGroups.flatMap((group:any)=>group.items.map((order:any)=>(order.orderNumber||order.id)+" ("+(group.warehouseMatchCount>1?"multiple active destination warehouses":"no active destination warehouse")+")"));
    let hadConflict=false;
    // Re-read the authoritative transfer queue immediately before writes.
    // The page refresh interval is not sufficient protection against a transfer
    // starting in another session while this assignment dialog remains open.
    let latestById=new Map<string,any>();
    let latestWarehouseById=new Map<string,any>();
    let latestWarehouseByOrderNumber=new Map<string,any>();
    if(assignableTransferOrders.some((order:any)=>order.source==="warehouse")){
      try{
        const latestResponse=await outgoingQuery.refetch({throwOnError:true});
        const latestOutgoing=latestResponse.data?.data?.outgoing||[];
        latestWarehouseById=new Map<string,any>();
        latestWarehouseByOrderNumber=new Map<string,any>();
        latestOutgoing.forEach((row:any)=>{
          const orderId=String(row.orderId||row.orderMongoId||"");
          const orderNumber=String(row.orderNumber||"");
          const key=orderId||orderNumber;
          if(!key)return;
          const previous=latestWarehouseById.get(key);
          const combined={
            ...(previous||row),
            ...row,
            outgoingTransferStatuses:[...new Set([
              ...(previous?.outgoingTransferStatuses||[]),
              ...transferStatusCandidates(row),
            ])],
          };
          latestWarehouseById.set(key,combined);
          if(orderNumber)latestWarehouseByOrderNumber.set(orderNumber,combined);
        });
      }catch(e:any){
        setWorking("");
        toast.error("Could not verify the latest outgoing transfer status. Refresh and try again.");
        return;
      }
    }
    if(assignableTransferOrders.some((order:any)=>order.source==="farmer")){
      try{
        const latestResponse=await api.get("/warehouse/me/farmer-fulfillment-transfers");
        const latestPayload=latestResponse?.data||latestResponse;
        const latestFarmerOrders=latestPayload?.transfers||latestPayload?.data?.transfers||[];
        latestById=new Map(latestFarmerOrders.map((x:any)=>[String(x.id||x._id||x.orderId||""),x]));
      }catch(e:any){
        setWorking("");
        toast.error("Could not verify the latest transfer status. Refresh and try again.");
        return;
      }
    }
    const warehouseOrderKey=(order:any)=>String(order.orderId||order.orderNumber||order.id);
    const warehouseOrdersToAssign=new Set<string>();
    for(const order of assignableTransferOrders.filter((item:any)=>item.source==="warehouse")){
      const latest=latestWarehouseById.get(String(order.orderId||""))||latestWarehouseByOrderNumber.get(String(order.orderNumber||""));
      if(!latest){
        skipped.push((order.orderNumber||order.id)+" (not found in the latest outgoing queue)");
        continue;
      }
      const status=destinationLegStatus(latest);
      const dispatchStatus=dispatchStatusOf({...latest,source:"warehouse"});
      if(["assigned","in_transit","arrived_at_destination","received_at_destination"].includes(status)||dispatchStatus!=="Ready for Dispatch"){
        skipped.push((order.orderNumber||order.id)+" ("+(status||dispatchStatus).replace(/_/g," ")+")");
        continue;
      }
      warehouseOrdersToAssign.add(warehouseOrderKey(order));
    }
    // Preflight every ordinary warehouse order before creating any transfer.
    // This mirrors the single-order readiness audit and prevents a multi-select
    // batch from assigning only its first few orders before a later one fails.
    try{
      const warehouseOrders=assignableTransferOrders.filter((order:any)=>order.source==="warehouse"&&warehouseOrdersToAssign.has(warehouseOrderKey(order)));
      await Promise.all(warehouseOrders.map(async(order:any)=>{
        if(!order.orderId||!isDatabaseId(order.orderId))throw new Error((order.orderNumber||order.id)+": customer order database ID is missing or invalid");
        const response=await api.get("/warehouse/me/orders/"+encodeURIComponent(order.orderId)+"/fulfillment-check");
        // Axios response.data is the API envelope { success, data: { readyForDispatch, ... } }.
        // Unwrap both layers; reading only response.data makes readyForDispatch undefined
        // and incorrectly blocks every order with the generic "not ready" message.
        const apiPayload=response?.data??response;
        const audit=apiPayload?.data??apiPayload;
        if(!audit?.readyForDispatch){
          const missing=(audit?.missingItems||[]).map((item:any)=>item.productName||item.productId||"shipment item");
          const outgoing=(audit?.missingOutgoing||[]).map((item:any)=>item.productName||item.productId||"shipment item");
          const reasons=[
            ...((audit?.readinessReasons||[]).filter((reason:string)=>Boolean(reason))),
            !audit?.allPackingVerified?"packing verification is incomplete":null,
            missing.length?"packed quantity is incomplete for "+missing.join(", "):null,
            outgoing.length?"outgoing shipment quantity is incomplete for "+outgoing.join(", "):null,
            audit?.shortagePending?"a stock shortage is still unresolved":null,
          ].filter(Boolean);
          throw new Error((order.orderNumber||order.id)+": "+(reasons.join("; ")||"order is not ready for dispatch"));
        }
      }));
    }catch(error:any){
      setWorking("");
      toast.error(error?.response?.data?.detail?.message||error?.response?.data?.detail||error?.message||"Packing verification failed. No transfer partners were assigned.");
      return;
    }
    for(const group of assignableTransferGroups){
      const teamId=transferTeamByGroup[group.key];
      const ordersToAssign=group.items.filter((order:any)=>
        order.source==="warehouse"&&warehouseOrdersToAssign.has(warehouseOrderKey(order))
      );
      for(const order of group.items.filter((item:any)=>item.source==="farmer")){
        const latest=latestById.get(String(order.id));
        if(!latest){
          skipped.push((order.orderNumber||order.id)+" (not found in latest transfer queue)");
          continue;
        }
        const legStatus=destinationLegStatus(latest);
        if(["in_transit","arrived_at_destination","received_at_destination","assigned"].includes(legStatus)){
          skipped.push((order.orderNumber||order.id)+" ("+legStatus.replace(/_/g," ")+")");
          continue;
        }
        ordersToAssign.push(order);
      }
      if(ordersToAssign.length){
        try{
          const response=await api.post("/warehouse/me/warehouse-fulfillment-transfers/assign-partner",{
            orders:ordersToAssign.map((order:any)=>({
              orderId:order.orderId,
              deliveryPartnerId:teamId,
              destinationWarehouseId:String(group.warehouse?.id||group.warehouse?._id||""),
            })),
          });
          const payload=response?.data??response;
          const result=payload?.data??payload;
          const count=Number(result?.count??result?.assignments?.length??ordersToAssign.length);
          assigned+=count;
        }catch(e:any){
          const detail=e?.response?.data?.detail;
          const message=typeof detail==="string"?detail:detail?.message||e?.message||"Transfer partner assignment failed";
          hadConflict=hadConflict||e?.status===409;
          errors.push(ordersToAssign.map((order:any)=>order.orderNumber||order.id).join(", ")+": "+message);
        }
      }
    }
    setWorking("");
    await refresh();
    if(hadConflict){
      setTransferPreparationOpen(false);
      clearSelectedOrders();
    }
    if(errors.length){
      toast.error(errors.slice(0,3).join("; "));
      return;
    }
    if(skipped.length&&assigned===0){
      setTransferPreparationOpen(false);
      clearSelectedOrders();
      toast.error("No transfer partner was assigned. These orders are no longer eligible for transfer assignment: "+skipped.slice(0,4).join("; "));
      return;
    }
    if(skipped.length)toast.success("Assigned "+assigned+" transfer partner(s). Some selected orders were left unchanged: "+skipped.slice(0,3).join("; "));
    else if(dispatched)toast.success("Assigned the selected transfer partner and dispatched "+dispatched+" order(s) to the destination warehouse.");
    else toast.success("Assigned the selected transfer partner for "+assigned+" order(s).");
    setTransferPreparationOpen(false);
  };
  const selectAllEligibleOrders=()=>{
    setLocalHubBatchResolution(null);setLocalHubBatchPartnerByGroup({});setLocalHubBatchResult(null);
    setSelectedOrders(Object.fromEntries(filtered.filter(isSelectableForOperations).map((o:any)=>[o.source+":"+o.id,true])));
  };
  const clearSelectedOrders=()=>{
    setSelectedOrders({});setLocalHubBatchResolution(null);setLocalHubBatchPartnerByGroup({});setLocalHubBatchResult(null);
  };
  const assignSelectedSameDistrictPartner=async()=>{
    // The Operations panel is bound to the single order shown in its detail
    // panel. Do not use the global checkbox selection here: it can retain
    // earlier multi-select state and silently assign more orders than the
    // operator is currently viewing.
    const localHubOrders=selected?[selected]:[];
    if(!localHubOrders.length){toast.error("Select one Same-District Warehouse order first");return;}
    if(localHubOrders[0].source!=="warehouse"||localHubOrders[0].route!=="same_district"){
      toast.error("Select a Same-District Warehouse Route order");return;
    }
    if(localHubOrders[0].dispatchStatus!=="Ready for Dispatch"){
      toast.error("This order is not Ready for Dispatch");return;
    }
    const hubIds=Array.from(new Set(localHubOrders.map((o:any)=>getSelectedHubId(o)).filter(Boolean)));
    if(hubIds.length!==1||!localHubOrders[0].orderId||!getSelectedHubId(localHubOrders[0])){
      toast.error("The selected order must have a valid customer order ID and confirmed Local Hub.");
      return;
    }
    const partnerId=partnerByOrder[localHubOrders[0].id];
    if(!partnerId){toast.error("Select an approved Local Hub pickup partner first");return;}
    const team=localHubTeams.find((item:any)=>item.id===partnerId);
    const totalQuantity=localHubOrders.reduce((sum:number,o:any)=>sum+orderQuantity(o),0);
    if(!team||Number(team.capacity||0)<totalQuantity){toast.error("The selected pickup partner does not have enough vehicle capacity for the selected orders");return;}
    setWorking("assign-local-hub-partner");
    try{
      const result=await api.post("/warehouse/me/local-hubs/"+hubIds[0]+"/assign-partner",{
        orderIds:localHubOrders.map((o:any)=>o.orderId),
        deliveryPartnerId:partnerId,
      });
      toast.success(result?.message||result?.data?.message||"Pickup partner assigned. Orders are now available in Delivery Partner → Local Hub Transfers.");
    }catch(error:any){
      toast.error(error?.response?.data?.detail||error?.message||"Unable to assign the Local Hub pickup partner");
    }finally{
      setWorking("");
      await refresh();
    }
  };
  const confirmSelectedSameDistrictDispatch=async()=>{
    const targets=selectedDispatchOrders.filter((o:any)=>o.source==="warehouse"&&o.route==="same_district"&&o.dispatchStatus==="Partner Assigned");
    if(!targets.length){toast.error("Assign a pickup partner before confirming warehouse dispatch");return;}
    setWorking("confirm-local-hub-dispatch");
    const failures:string[]=[];let confirmed=0;
    for(const order of targets){
      try{
        const hubId=getSelectedHubId(order);
        if(!hubId||!order.orderId)throw new Error("Local Hub or customer order reference is missing");
        await api.post("/warehouse/me/local-hubs/"+hubId+"/orders/"+order.orderId+"/dispatch",{});
        confirmed++;
      }catch(error:any){failures.push((order.orderNumber||order.id)+": "+(error?.response?.data?.detail||error?.message||"Confirmation failed"));}
    }
    setWorking("");
    if(confirmed)toast.success("Warehouse dispatch confirmed for "+confirmed+" order(s). The assigned partner can now start the transfer.");
    if(failures.length)toast.error(failures.length+" order(s) could not be confirmed: "+failures.slice(0,3).join("; "));
    await refresh();
  };
  const resolveSelectedLocalHubBatch=async(orderRows:any[])=>{
    const orderIds=orderRows.map((order:any)=>String(order.orderId||order.id||"")).filter(Boolean);
    if(orderIds.length!==orderRows.length||orderIds.some((id:string)=>!isDatabaseId(id))){
      toast.error("Every selected order must have a valid customer order ID before Local Hub matching.");
      return;
    }
    setWorking("resolve-local-hub-groups");
    setLocalHubBatchDialogOpen(true);
    setLocalHubBatchResolution(null);
    setLocalHubBatchPartnerByGroup({});
    setLocalHubBatchResult(null);
    setSelectedKey("");
    try{
      const response=await api.post("/warehouse/me/local-hubs/resolve-selection",{orderIds});
      const payload=response?.data?.data||response?.data||response;
      const groups=Array.isArray(payload?.groups)?payload.groups:[];
      const unresolved=Array.isArray(payload?.unresolvedOrders)?payload.unresolvedOrders:[];
      const matchedCount=groups.reduce((sum:number,group:any)=>sum+(group.orders||[]).length,0);
      setLocalHubBatchResolution({...payload,groups,unresolvedOrders:unresolved,requestedOrderIds:orderIds});
      if(unresolved.length||matchedCount!==orderIds.length){
        toast.error("Automatic Local Hub matching completed with "+matchedCount+" of "+orderIds.length+" orders matched. Review the unresolved orders.");
      }else{
        toast.success("Automatically grouped "+matchedCount+" orders into "+groups.length+" Local Hub transfer group(s).");
      }
    }catch(error:any){
      const message=error?.response?.data?.detail||error?.message||"Unable to calculate Local Hub groups.";
      setLocalHubBatchResolution({requestedOrderIds:orderIds,groups:[],unresolvedOrders:[],error:String(message),selectedOrderCount:orderIds.length,matchedOrderCount:0});
      toast.error(String(message));
    }finally{
      setWorking("");
    }
  };
  const confirmAutoLocalHubBatch=async()=>{
    if(!localHubBatchFullyResolved){
      toast.error("Resolve every selected order to an eligible Local Hub before confirming this batch.");
      return;
    }
    if(!localHubBatchPartnersComplete){
      toast.error("Assign an approved pickup partner with sufficient capacity to every Local Hub group.");
      return;
    }
    setWorking("confirm-local-hub-batch");
    const successfulGroups:any[]=[];
    const failures:any[]=[];
    for(const group of localHubBatchGroups){
      const hubId=String(group.hubId||"");
      const orderIds=(group.orders||[]).map((order:any)=>String(order.orderId||"")).filter(Boolean);
      const partnerId=String(localHubBatchPartnerByGroup[hubId]||"");
      const team=localHubTeams.find((item:any)=>item.id===partnerId);
      if(!hubId||!orderIds.length||!team){
        failures.push({hubName:group.hubName||"Local Hub",reason:"A valid hub, order list or pickup partner is missing."});
        continue;
      }
      try{
        await api.post("/warehouse/me/local-hubs/"+hubId+"/assign-partner",{
          orderIds,
          deliveryPartnerId:partnerId,
        });
        let authorized=0;
        const authorizationErrors:string[]=[];
        for(const orderId of orderIds){
          try{
            await api.post("/warehouse/me/local-hubs/"+hubId+"/orders/"+orderId+"/dispatch",{});
            authorized++;
          }catch(error:any){
            const reason=error?.response?.data?.detail||error?.message||"Dispatch authorization failed";
            const order=(group.orders||[]).find((item:any)=>String(item.orderId)===orderId);
            authorizationErrors.push((order?.orderNumber||orderId)+": "+reason);
          }
        }
        successfulGroups.push({
          hubId,hubName:group.hubName||"Local Hub",orderCount:orderIds.length,
          partnerName:team.name,vehicle:team.vehicleNumber||team.vehicle||"Vehicle not recorded",
          totalQuantity:Number(group.totalQuantity||0),authorizedOrderCount:authorized,
          authorizationErrors,
        });
        if(authorizationErrors.length)failures.push({hubName:group.hubName||"Local Hub",reason:authorizationErrors.join("; ")});
      }catch(error:any){
        failures.push({
          hubName:group.hubName||"Local Hub",
          reason:error?.response?.data?.detail||error?.message||"Partner assignment failed",
        });
      }
    }
    const outcome={successfulGroups,failures,totalOrders:localHubBatchMatchedCount,completedAt:new Date().toISOString()};
    setLocalHubBatchResult(outcome);
    setWorking("");
    await refresh();
    const assignedCount=successfulGroups.reduce((sum:number,group:any)=>sum+group.orderCount,0);
    const authorizedCount=successfulGroups.reduce((sum:number,group:any)=>sum+group.authorizedOrderCount,0);
    if(!failures.length&&assignedCount===localHubBatchMatchedCount){
      toast.success("Successfully assigned pickup partners and authorized "+authorizedCount+" Local Hub transfer(s).");
    }else{
      toast.error("Assigned "+assignedCount+" of "+localHubBatchMatchedCount+" Local Hub orders. Review the result panel for any failed groups.");
    }
  };
  const bulkProcessSelected=async()=>{
    const chosen=eligibleSelectedDispatchOrders;
    const skipped=blockedSelectedDispatchOrders;
    if(!selectedDispatchOrders.length){toast.error("Select at least one order first");return;}
    if(chosen.length>1&&chosen.length===selectedDispatchOrders.length&&chosen.every((order:any)=>!order.isB2BDeliveryGroup&&order.route==="same_district")){
      await resolveSelectedLocalHubBatch(chosen);
      return;
    }
    if(!chosen.length){
      const details=skipped.slice(0,3).map((o:any)=>o.orderNumber+": "+o.dispatchStatus+(o.source==="farmer"&&!o.physicalReceiptConfirmed?" · physical receipt not confirmed":"")).join("; ");
      toast.error("None of the selected orders is ready for dispatch. "+details);
      return;
    }
    const localHubOrders=chosen.filter((o:any)=>o.source==="warehouse"&&o.route==="same_district");
    if(localHubOrders.length){
      if(localHubOrders.length!==chosen.length){
        toast.error("Process Same-District Local Hub orders separately from other route types.");
        return;
      }
      const hubIds=Array.from(new Set(localHubOrders.map((o:any)=>getSelectedHubId(o)).filter(Boolean)));
      if(hubIds.length!==1||localHubOrders.some((o:any)=>!o.orderId||!getSelectedHubId(o))){
        toast.error("Selected orders must have valid customer order IDs and belong to the same confirmed Local Hub. Process different hubs separately.");
        return;
      }
      const selectedPartnerId=partnerByOrder[selected?.id]||partnerByOrder[localHubOrders[0].id];
      if(!selectedPartnerId){
        toast.error("Choose an approved pickup partner in the Operations panel before assigning these orders.");
        return;
      }
      const team=teams.find((item:any)=>item.id===selectedPartnerId);
      const totalQuantity=localHubOrders.reduce((sum:number,o:any)=>sum+orderQuantity(o),0);
      if(!team||Number(team.capacity||0)<totalQuantity){
        toast.error("The selected pickup partner does not have enough available vehicle capacity for all selected orders.");
        return;
      }
      setWorking("assign-local-hub-partner");
      try{
        const result=await api.post("/warehouse/me/local-hubs/"+hubIds[0]+"/assign-partner",{
          orderIds:localHubOrders.map((o:any)=>o.orderId),
          deliveryPartnerId:selectedPartnerId,
        });
        toast.success(result?.message||result?.data?.message||"Pickup partner assigned. The orders are now available in Delivery Partner → Local Hub Transfers.");
      }catch(error:any){
        toast.error(error?.response?.data?.detail||error?.message||"Unable to assign the Local Hub pickup partner");
      }finally{
        setWorking("");
        await refresh();
      }
      return;
    }
    setWorking("bulk-process");
    let done=0;const errors:string[]=[];
    for(const o of chosen){
      try{
        if(o.source==="farmer"){
          if(o.route==="inter_district")throw new Error("Inter-District orders must use the destination-warehouse transfer assignment operation. Local Hub and generic bulk dispatch are not available for this route.");
          if(!o.physicalReceiptConfirmed&&destinationLegStatus(o)!=="received_at_destination")throw new Error("Physical receipt is not confirmed");
          if(o.route==="nearby"){
            await api.post("/warehouse/me/farmer-fulfillment/"+o.id+"/publish-nearby-delivery");
          }else if(o.route==="same_district"){
            if(o.currentWarehouseRole==="destination") await api.post("/warehouse/me/farmer-fulfillment/"+o.id+"/handoff-local-hub");
            else await api.post("/warehouse/me/farmer-fulfillment/"+o.id+"/dispatch-to-local-hub");
          }else if(o.route==="multi_warehouse"&&o.canDispatchToConsolidation){
            await api.post("/warehouse/me/farmer-fulfillment/"+o.id+"/dispatch-to-consolidation");
          }else throw new Error("This order's route or current stage needs review before processing");
        }else{
          if(!o.orderId)throw new Error("Customer order reference is missing");
          if(o.route==="inter_district")throw new Error("Inter-District orders must use the destination-warehouse transfer assignment dialog.");
          const check=await api.get("/warehouse/me/orders/"+o.orderId+"/fulfillment-check");
          const audit=check?.data||check;
          if(!audit?.readyForDispatch)throw new Error("Packing verification is incomplete");
          if(o.route==="nearby"){
            await api.post("/warehouse/me/outgoing/"+o.id+"/delivery-route",{route:"nearby",radius:o.nearbyThresholdKm??15});
          }else if(o.route==="same_district"){
            const hub=getSelectedHubId(o);if(!hub)throw new Error("No active local hub could be matched to "+o.orderNumber+". Verify the delivery address and local-hub coverage.");
            await api.post("/warehouse/me/local-hubs/"+hub+"/orders/"+o.orderId+"/dispatch",{});
          }else throw new Error("Route needs review before processing");
        }
        done++;
      }catch(e:any){errors.push((o.orderNumber||o.id)+": "+(e?.message||"processing failed"));}
    }
    if(done)toast.success("Processed "+done+" eligible order(s) across farmer and warehouse workflows");
    if(skipped.length)toast("Skipped "+skipped.length+" selected order(s) because they are not ready for dispatch.",{icon:"⚠️"});
    if(errors.length)toast.error(errors.length+" eligible order(s) need attention: "+errors.slice(0,3).join("; "));
    // Keep the processed rows selected so the Operations panel can expose
    // the next stage (pickup-team assignment) immediately after refresh.
    setWorking("");await refresh();
  };
  const dispatchB2BBusinessDelivery=async(group:any)=>{
    const partnerId=String(b2bDeliveryPartnerByGroup[group.key]||"");
    const team=teams.find((entry:any)=>entry.id===partnerId);
    if(!group.readyOrders.length){toast.error("There are no unassigned B2B portions ready for final delivery.");return;}
    if(!team){toast.error("Select an approved final-delivery partner for this destination warehouse.");return;}
    if(!(Number(team.capacity||0)>0)||Number(team.capacity)<Number(group.pendingQuantity||0)){
      toast.error("The selected delivery partner's registered vehicle capacity is insufficient for the remaining B2B quantity.");
      return;
    }
    setWorking("b2b-delivery:"+group.key);
    let dispatched=0;
    const failures:string[]=[];
    for(const order of group.readyOrders){
      try{
        await api.put("/b2b/warehouse/fulfillment/"+encodeURIComponent(order.id),{
          action:"dispatch_to_buyer",
          deliveryPartner:partnerId,
          notes:b2bDeliveryNotesByGroup[group.key]||"Final business delivery assigned from Fulfillment & Dispatch.",
        });
        dispatched++;
      }catch(error:any){
        const detail=error?.response?.data?.detail||error?.message||"Final delivery assignment failed";
        failures.push((order.orderNumber||order.id)+": "+String(detail));
      }
    }
    if(dispatched)toast.success("Assigned final delivery partner "+team.name+" and dispatched "+dispatched+" B2B portion(s) for "+group.rfqReference+".");
    if(failures.length)toast.error("Some B2B portions were not dispatched: "+failures.slice(0,3).join("; "));
    setWorking("");
    await b2bFulfillmentQuery.refetch();
  };
  const loading=farmerQuery.isLoading||outgoingQuery.isLoading||consolidationQuery.isLoading||destinationWarehousesQuery.isLoading||b2bFulfillmentQuery.isLoading;
  return <div className="fulfillment-dispatch-page mx-auto w-full max-w-[1700px] space-y-3 pb-8">
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3"><div className="rounded-xl bg-emerald-50 p-3 text-emerald-700"><Truck className="h-7 w-7"/></div><div className="min-w-0"><h1 className="text-2xl font-bold tracking-tight text-slate-950">Fulfillment &amp; Dispatch</h1><p className="text-sm text-slate-600">Manage farmer fulfillment, warehouse transfers and customer deliveries.</p></div></div>
        <div className="flex flex-wrap items-center gap-2"><Button variant="outline" onClick={()=>refresh()} disabled={farmerQuery.isFetching||outgoingQuery.isFetching||b2bFulfillmentQuery.isFetching}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button><Button variant="outline" onClick={()=>toast("Select an order to view its route-specific steps and available actions.")}><CheckCircle2 className="mr-2 h-4 w-4"/>Workflow Guide</Button></div>
      </div>
    </div>

    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5 2xl:grid-cols-9 fulfillment-summary-grid">
      <Card className="fulfillment-summary-card"><CardContent className="flex h-[104px] min-w-0 items-center gap-2 p-3"><div className="rounded-full bg-emerald-50 p-2.5 text-emerald-700"><Package className="h-5 w-5"/></div><div className="min-w-0 flex-1"><p className="text-[11px] leading-tight text-slate-600">All Orders</p><p className="mt-1 text-2xl font-bold">{orders.length}</p><p className="text-[11px] text-slate-500">Both sources</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-emerald-200 bg-emerald-50/60"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-emerald-100 p-2.5 text-emerald-700"><Leaf className="h-5 w-5"/></div><div className="min-w-0 flex-1"><p className="text-[11px] leading-tight text-emerald-800">Farmer Orders</p><p className="mt-1 text-2xl font-bold">{orders.filter((x:any)=>x.source==="farmer").length}</p><p className="text-[11px] text-emerald-800">Source share · {orders.length?Math.round(orders.filter((x:any)=>x.source==="farmer").length/orders.length*100):0}%</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-blue-200 bg-blue-50/60"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-blue-100 p-2.5 text-blue-700"><Warehouse className="h-5 w-5"/></div><div className="min-w-0 flex-1"><p className="text-[11px] leading-tight text-blue-800">Warehouse Orders</p><p className="mt-1 text-2xl font-bold">{orders.filter((x:any)=>x.source==="warehouse").length}</p><p className="text-[11px] text-blue-800">Source share · {orders.length?Math.round(orders.filter((x:any)=>x.source==="warehouse").length/orders.length*100):0}%</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-emerald-200 bg-emerald-50/40"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-emerald-100 p-2.5 text-emerald-700"><Package className="h-5 w-5"/></div><div><p className="text-xs text-slate-600">Ready for Transfer / Delivery</p><p className="mt-1 text-2xl font-bold">{stageCounts["To Route"]||0}</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-blue-200 bg-blue-50/50"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-blue-100 p-2.5 text-blue-700"><ArrowLeftRight className="h-5 w-5"/></div><div><p className="text-xs text-slate-600">Transfer in Progress</p><p className="mt-1 text-2xl font-bold">{stageCounts["In Transfer"]||0}</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-amber-200 bg-amber-50/50"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-amber-100 p-2.5 text-amber-700"><Truck className="h-5 w-5"/></div><div><p className="text-xs text-slate-600">Ready for Dispatch</p><p className="mt-1 text-2xl font-bold">{stageCounts["To Dispatch"]||0}</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-violet-200 bg-violet-50/50"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-violet-100 p-2.5 text-violet-700"><Truck className="h-5 w-5"/></div><div><p className="text-xs text-slate-600">Out for Delivery</p><p className="mt-1 text-2xl font-bold">{orders.filter((o:any)=>[o.status,o.transferStatus,o.dispatchStatus,o.orderStatus,o.fulfillmentStatus,o.currentStage,o.stage].some((v:any)=>["out_for_delivery","dispatched_to_customer","delivery_in_progress"].includes(norm(v)))).length}</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-green-200 bg-green-50/50"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-green-100 p-2.5 text-green-700"><CheckCircle2 className="h-5 w-5"/></div><div><p className="text-xs text-slate-600">Delivered</p><p className="mt-1 text-2xl font-bold">{stageCounts["Delivered"]||0}</p></div></CardContent></Card>
      <Card className="fulfillment-summary-card border-red-200 bg-red-50/50"><CardContent className="flex h-full min-h-[104px] items-center gap-2 p-3"><div className="rounded-full bg-red-100 p-2.5 text-red-700"><AlertTriangle className="h-5 w-5"/></div><div><p className="text-xs text-red-800">Needs Attention</p><p className="mt-1 text-2xl font-bold">{routeCounts.route_review}</p></div></CardContent></Card>
    </div>

    <div className="grid min-w-0 items-stretch gap-3 xl:grid-cols-[minmax(250px,0.88fr)_minmax(0,1.85fr)_minmax(330px,1.12fr)] 2xl:grid-cols-[minmax(270px,0.88fr)_minmax(0,1.85fr)_minmax(360px,1.12fr)]">
      <Card className="min-w-0 overflow-hidden xl:min-h-[680px]"><CardContent className="space-y-3 p-4">
        <div className="flex items-center justify-between gap-2"><div><h2 className="text-lg font-bold">Route Groups</h2><p className="text-xs text-muted-foreground">Choose a route to view its orders.</p></div><Badge variant="outline">{activeRoute==="all"?orders.length:routeCounts[activeRoute]} orders</Badge></div>
        <button type="button" onClick={()=>{setActiveRoute("all");setActiveStage("All");setSelectedKey("");setSelectedOrders({});}} className={"flex w-full items-center gap-3 rounded-xl border p-3 text-left "+(activeRoute==="all"?"border-emerald-500 bg-emerald-50 ring-1 ring-emerald-100":"hover:border-emerald-300")}><span className="rounded-lg bg-emerald-50 p-2 text-emerald-700"><Package className="h-4 w-4"/></span><span className="min-w-0 flex-1"><span className="block text-sm font-semibold">All Orders</span><span className="block text-xs text-muted-foreground">All transfer and delivery orders</span></span><Badge variant="secondary">{orders.length}</Badge></button>
        {ROUTES.map(r=><button type="button" key={r.key} onClick={()=>{const nextRoute=activeRoute===r.key?"all":r.key;setActiveRoute(nextRoute);setActiveStage("All");setSelectedKey("");setSelectedOrders({});}} className={"flex w-full items-center gap-3 rounded-xl border p-3 text-left transition-colors "+(activeRoute===r.key?"border-emerald-500 bg-emerald-50 ring-1 ring-emerald-100":"border-slate-200 hover:border-emerald-300 hover:bg-slate-50")}><span className="rounded-lg bg-emerald-50 p-2 text-emerald-700">{r.key==="nearby"?<Truck className="h-4 w-4"/>:r.key==="inter_district"?<ArrowLeftRight className="h-4 w-4"/>:r.key==="multi_warehouse"?<Package className="h-4 w-4"/>:r.key==="business_delivery"?<Warehouse className="h-4 w-4"/>:<MapPin className="h-4 w-4"/>}</span><span className="min-w-0 flex-1"><span className="block text-sm font-semibold">{r.label}</span><span className="mt-0.5 block text-xs text-muted-foreground">{r.description}</span></span><Badge variant="secondary">{routeCounts[r.key]}</Badge></button>)}
      </CardContent></Card>

      <Card className="min-w-0 overflow-hidden xl:min-h-[680px]"><CardContent className="space-y-3 p-4">
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div><div className="flex flex-wrap items-center gap-2"><h2 className="text-lg font-bold">Orders ({filtered.length})</h2>{activeRoute!=="all"&&<Badge variant="outline">{ROUTES.find(r=>r.key===activeRoute)?.label}</Badge>}</div><p className="mt-1 text-xs text-muted-foreground">Select an order to view its route-specific operations.</p></div>
            <select aria-label="Sort orders" className="h-9 min-w-[160px] rounded-lg border border-slate-200 bg-white px-3 text-xs font-semibold text-slate-700 shadow-sm focus:border-emerald-500 focus:outline-none" value={sortOrder} onChange={e=>setSortOrder(e.target.value as "nearest"|"farthest"|"newest"|"oldest")}><option value="nearest">Nearest delivery first</option><option value="farthest">Farthest delivery first</option><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select>
          </div>
          <div data-testid="dispatch-status-filters" className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {dispatchFilterNames.map((status)=>(
              <button key={status} type="button" onClick={()=>{setActiveStage(status);setSelectedOrders({});setSelectedKey("");}} className={"flex min-w-0 items-center justify-between gap-2 rounded-xl border px-3 py-2.5 text-left text-xs font-semibold transition-colors "+(activeStage===status?"border-emerald-600 bg-emerald-700 text-white shadow-sm":status==="Partner Assigned"?"border-blue-200 bg-blue-50/60 text-blue-900 hover:bg-blue-100":status==="Dispatched / In Transit"?"border-amber-200 bg-amber-50/60 text-amber-900 hover:bg-amber-100":status==="Delivered"?"border-green-200 bg-green-50/60 text-green-900 hover:bg-green-100":"border-emerald-200 bg-emerald-50/60 text-emerald-900 hover:bg-emerald-100")}>
                <span className="min-w-0 leading-4">{status}</span><span className={"shrink-0 rounded-full px-2 py-0.5 text-[10px] "+(activeStage===status?"bg-white/20 text-white":"bg-white/80 text-slate-700")}>{dispatchCounts[status]||0}</span>
              </button>
            ))}
          </div>
          <div className="grid w-full grid-cols-3 gap-2 rounded-xl border border-slate-200 bg-slate-50 p-1">
            {([{key:"all",label:"All Orders",count:sourceSectionBase.length},{key:"farmer",label:"Farmer Orders",count:sourceSectionBase.filter((o:any)=>o.source==="farmer").length},{key:"warehouse",label:"Warehouse Orders",count:sourceSectionBase.filter((o:any)=>o.source==="warehouse").length}] as const).map(option=><button key={option.key} type="button" onClick={()=>setSourceFilter(option.key)} className={"flex min-w-0 items-center justify-center gap-2 rounded-lg px-2 py-2.5 text-center text-xs font-semibold transition-colors "+(sourceFilter===option.key?"bg-emerald-700 text-white shadow-sm":"text-slate-600 hover:bg-white hover:text-slate-900")}><span className="truncate">{option.label}</span><span className={"shrink-0 rounded-full px-1.5 py-0.5 text-[10px] "+(sourceFilter===option.key?"bg-white/20 text-white":"bg-white text-slate-500")}>{option.count}</span></button>)}
          </div>
          <div className="flex min-w-0 items-center gap-2">
            <div className="relative min-w-0 flex-1"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"/><Input className="h-10 rounded-lg border-slate-200 bg-white pl-9 text-xs" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search by order number, customer, product or district..."/></div>
            <Button size="sm" variant="outline" className="h-10 rounded-lg px-3" onClick={()=>{setSearch("");setSourceFilter("all");setSortOrder("nearest");setActiveStage("Ready for Dispatch");setSelectedOrders({});setSelectedKey("");}}>Clear</Button>
          </div>
        </div>
        {filtered.length===0?<div className="rounded-xl border border-dashed p-10 text-center"><Package className="mx-auto h-9 w-9 text-muted-foreground"/><p className="mt-3 font-semibold">No orders in this route group</p><p className="text-sm text-muted-foreground">Choose another route group or clear the search.</p></div>:<div className="fulfillment-orders-table w-full rounded-xl border"><table className="w-full min-w-0 table-fixed text-left text-xs"><thead className="bg-slate-50 text-xs text-slate-600"><tr><th className="w-10 min-w-10 px-2 py-2 text-center"><input type="checkbox" aria-label="Select all eligible visible orders" title="Select all eligible visible orders" checked={visibleEligibleDispatchOrders.length>0&&visibleEligibleDispatchOrders.every((o:any)=>Boolean(selectedOrders[o.source+":"+o.id]))} disabled={!visibleEligibleDispatchOrders.length} onChange={e=>{setLocalHubBatchResolution(null);setLocalHubBatchPartnerByGroup({});setLocalHubBatchResult(null);setSelectedOrders(v=>({...v,...Object.fromEntries(visibleEligibleDispatchOrders.map((o:any)=>[o.source+":"+o.id,e.target.checked]))}));}} className="h-5 w-5 cursor-pointer accent-emerald-600 disabled:cursor-not-allowed disabled:opacity-40"/></th><th className="w-[16%] px-1.5 py-2">Order ID</th><th className="w-[17%] px-2 py-2">Customer / Buyer</th><th className="w-[14%] px-2 py-2">Products</th><th className="w-[7%] px-2 py-2">Qty.</th><th className="w-[15%] px-1.5 py-2">Route</th><th className="w-[12%] px-1.5 py-2">Delivery distance</th><th className="w-[17%] px-1.5 py-2">Status</th></tr></thead><tbody className="divide-y">{filtered.map((o:any)=>{const key=o.source+":"+o.id;const canBulk=isSelectableForOperations(o);const distance=o.routeDistanceKm==null||o.routeDistanceKm===""?geoDistanceKm(o.currentWarehouseLocation||o.sourceWarehouseLocation||o.warehouseLocation||o.warehouse?.location,orderDestinationPoint(o)):Number(o.routeDistanceKm);return <tr key={key} onClick={()=>setSelectedKey(key)} aria-selected={selectedKey===key} title={canBulk?"Open order details; use the checkbox to select for dispatch":"Open blocked order details to review the route issue"} className={"cursor-pointer transition-colors "+(selectedKey===key?"bg-emerald-50 ring-1 ring-inset ring-emerald-200":"hover:bg-slate-50")}><td className="w-10 min-w-10 px-2 py-2 text-center align-middle"><input type="checkbox" aria-label={"Select "+o.orderNumber+" for dispatch"} title={canBulk?"Select "+o.orderNumber:"Not eligible for dispatch: "+o.dispatchStatus} checked={Boolean(selectedOrders[key])} disabled={!canBulk} onClick={e=>e.stopPropagation()} onChange={e=>{setLocalHubBatchResolution(null);setLocalHubBatchPartnerByGroup({});setLocalHubBatchResult(null);setSelectedOrders(v=>({...v,[key]:e.target.checked}));if(e.target.checked)setSelectedKey(key);}} className="h-5 w-5 cursor-pointer accent-emerald-600 disabled:cursor-not-allowed disabled:opacity-30"/></td><td className="px-1.5 py-2 align-middle"><button type="button" title={o.orderNumber} onClick={()=>setSelectedKey(key)} className="block w-full max-w-full whitespace-normal break-all text-left text-[10px] leading-4 font-semibold text-emerald-900 hover:underline">{o.orderNumber}</button><p className="mt-0.5 truncate text-[9px] text-muted-foreground">{o.isB2BDeliveryGroup?"B2B · "+(o.originalOrderNumbers||[]).join(", "):o.source==="farmer"?"Farmer":"Warehouse"}</p>{o.route==="inter_district"&&<p className={"mt-1 text-[9px] font-semibold "+(destinationWarehouseMatches(o).length===1?"text-emerald-700":"text-rose-700")}>{destinationWarehouseMatches(o).length===1?destinationWarehouseMatches(o)[0].name:"There is no warehouse for this order"}</p>}</td><td className="px-1.5 py-2 align-middle"><span title={o.customerName} className="block whitespace-normal break-words text-[11px] leading-4 font-medium text-slate-700">{o.customerName}</span></td><td className="px-1.5 py-2 align-middle"><span title={o.itemSummary} className="block whitespace-normal break-words text-[11px] leading-4 text-slate-700">{o.itemSummary}</span></td><td className="px-2 py-2 align-middle whitespace-normal text-[11px] font-semibold text-slate-800">{o.quantitySummary}</td><td className="px-1.5 py-2 align-middle"><span className={"inline-flex max-w-full whitespace-normal rounded-md border px-1.5 py-1 text-[9px] font-semibold leading-3 "+(o.route==="nearby"||o.route==="same_district"?"border-emerald-200 bg-emerald-50 text-emerald-800":o.route==="inter_district"||o.route==="multi_warehouse"?"border-violet-200 bg-violet-50 text-violet-800":"border-amber-200 bg-amber-50 text-amber-800")}>{({nearby:"Nearby Delivery",same_district:"Same-District Delivery",inter_district:"Inter-District Transfer",multi_warehouse:"Multi-Warehouse",business_delivery:"B2B Business Delivery",route_review:"Route Review",needs_location:"Location Needed"} as Record<RouteKey,string>)[o.route]}</span></td><td className="px-1.5 py-2 align-middle text-[10px] font-semibold text-slate-700">{distance!==null&&Number.isFinite(distance)?distance.toFixed(1)+" km":"Not calculated"}</td><td className="px-1.5 py-2 align-middle"><span className={"inline-flex max-w-full whitespace-normal rounded-md border px-1.5 py-1 text-[9px] font-semibold leading-3 "+(o.stage==="In Transfer"?"border-blue-200 bg-blue-50 text-blue-800":o.stage==="Delivered"?"border-emerald-200 bg-emerald-50 text-emerald-800":o.stage==="To Dispatch"?"border-indigo-200 bg-indigo-50 text-indigo-800":o.stage==="To Receive"?"border-slate-200 bg-slate-50 text-slate-700":"border-emerald-200 bg-emerald-50 text-emerald-800")}>{o.dispatchStatus}</span></td></tr>})}</tbody></table></div>}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-xs text-muted-foreground"><span>{selectedDispatchOrders.length} order(s) selected</span><span>{filtered.length} order(s) shown</span></div>
      </CardContent></Card>

      <Card className="min-w-0 overflow-hidden border-emerald-200 shadow-sm xl:sticky xl:top-20 xl:min-h-[680px]">
        <div className="flex items-center justify-between gap-3 bg-gradient-to-r from-emerald-800 to-emerald-700 px-4 py-5 text-white">
          <div className="flex min-w-0 items-center gap-3">
            <div className="rounded-xl bg-white/15 p-2.5"><Truck className="h-6 w-6"/></div>
            <div className="min-w-0">
              <h2 className="text-xl font-bold leading-tight">Operations</h2>
              <p className="mt-1 text-xs text-emerald-50">Inspect orders and process eligible selections</p>
            </div>
          </div>
          <Badge className="shrink-0 border-white/20 bg-white px-3 py-1.5 text-sm font-semibold text-emerald-900">{selectedDispatchOrders.length} Selected</Badge>
        </div>
        <CardContent className="space-y-4 p-4">
        {(selectedDispatchOrders.length>1||transferPreparationOpen)&&<div className="space-y-4">
          <section className="overflow-hidden rounded-xl border border-emerald-100 bg-white">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-100 bg-emerald-50/80 px-3 py-3">
              <div className="flex items-center gap-2"><h3 className="text-sm font-bold text-emerald-950">Selected Orders</h3><Badge className="bg-emerald-700 text-white">{selectedDispatchOrders.length}</Badge></div>
              <div className="flex flex-wrap items-center gap-1">
                <Button size="sm" variant="outline" className="h-8 border-emerald-300 bg-white px-2 text-[11px]" onClick={selectAllEligibleOrders} disabled={!allEligibleDispatchOrders.length}><CheckCircle2 className="mr-1 h-3.5 w-3.5"/>Select all ready ({allEligibleDispatchOrders.length})</Button>
                <Button size="sm" variant="ghost" className="h-8 px-2 text-[11px] text-rose-700 hover:bg-rose-50" onClick={clearSelectedOrders}><RefreshCw className="mr-1 h-3.5 w-3.5"/>Clear selection</Button>
              </div>
            </div>
            <div className="max-h-[260px] divide-y divide-slate-100 overflow-y-auto">
              {selectedDispatchOrders.map((o:any)=><div key={o.source+":"+o.id} className="space-y-2 px-3 py-3">
                <div className="flex min-w-0 items-start gap-2.5">
                  <div className="mt-0.5 rounded-lg bg-slate-100 p-2 text-slate-600"><Package className="h-4 w-4"/></div>
                  <div className="min-w-0 flex-1">
                    <p className="break-all text-xs font-bold text-slate-900">{o.orderNumber}</p>
                    <p className="mt-0.5 text-[11px] leading-4 text-slate-600">{o.source==="farmer"?"Farmer":"Warehouse"} · {o.itemSummary} · {o.quantitySummary}</p>
                    <div className="mt-1 flex items-start gap-1.5 rounded-md bg-blue-50 px-2 py-1.5 text-[10px] leading-4 text-slate-700"><MapPin className="mt-0.5 h-3 w-3 shrink-0 text-blue-700"/><span className="min-w-0 break-words">{getDeliveryAddress(o)||"Delivery address not provided"}</span></div>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    <Badge className={o.dispatchStatus==="Ready for Dispatch"?"border border-emerald-200 bg-emerald-50 text-[10px] text-emerald-800":"border border-amber-200 bg-amber-50 text-[10px] text-amber-800"}>{o.dispatchStatus}</Badge>
                    <button type="button" className="text-[10px] font-semibold text-rose-600 hover:underline" onClick={()=>{setLocalHubBatchResolution(null);setLocalHubBatchPartnerByGroup({});setLocalHubBatchResult(null);setSelectedOrders(v=>({...v,[o.source+":"+o.id]:false}));}}>Remove</button>
                  </div>
                </div>
                
                {selectedDispatchOrders.length<=1&&o.source==="warehouse"&&o.route==="same_district"&&(()=>{const rec=getRecommendedHub(o);const chosen=getSelectedHubId(o);const candidates=localHubCandidatesForOrder(o,hubs);return <div className="ml-10 w-[calc(100%-2.5rem)] space-y-1"><select aria-label={"Local hub for "+o.orderNumber} className="h-9 w-full rounded-lg border border-slate-200 bg-white px-2 text-xs" value={chosen} onChange={e=>setHubByOrder(v=>({...v,[o.id]:e.target.value}))}><option value="">{rec?"Choose another Local Hub for this Taluk":"No active hub serves this Taluk"}</option>{candidates.map((h:any)=><option key={String(h.id||h._id)} value={String(h.id||h._id)}>{h.name||h.warehouseName} · {h.district||"District unavailable"}</option>)}</select>{rec&&<p className="text-[10px] text-emerald-700">Taluk match: {rec.name||rec.warehouseName} · {rec.district||"Same district"}</p>}</div>})()}
              </div>)}
            </div>
          </section>

          {isMultiSameDistrictSelection&&<section className="space-y-3 rounded-xl border border-emerald-200 bg-white p-3 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-gradient-to-r from-emerald-900 to-emerald-700 px-3 py-3 text-white">
              <div><p className="text-sm font-bold">Automatic Local Hub Assignment &amp; Partner Assignment</p><p className="mt-0.5 text-[10px] text-emerald-50">Analyze all selected orders, split by the best eligible Local Hub, then assign a pickup partner to each group.</p></div>
              <Badge className="border border-white/20 bg-white/15 text-white">{selectedDispatchOrders.length} orders selected</Badge>
            </div>
            <div className="grid grid-cols-3 gap-2">
              <div className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2"><p className="text-[9px] font-semibold uppercase tracking-wide text-slate-500">Selected</p><p className="mt-0.5 text-lg font-bold tabular-nums text-slate-900">{selectedDispatchOrders.length}</p></div>
              <div className="rounded-lg border border-emerald-100 bg-emerald-50 px-2.5 py-2"><p className="text-[9px] font-semibold uppercase tracking-wide text-emerald-700">Hub matched</p><p className="mt-0.5 text-lg font-bold tabular-nums text-emerald-950">{localHubBatchMatchesSelection?localHubBatchMatchedCount:0}</p></div>
              <div className="rounded-lg border border-amber-100 bg-amber-50 px-2.5 py-2"><p className="text-[9px] font-semibold uppercase tracking-wide text-amber-700">Need attention</p><p className="mt-0.5 text-lg font-bold tabular-nums text-amber-950">{localHubBatchMatchesSelection?localHubBatchUnresolved.length:0}</p></div>
            </div>
            {!localHubBatchMatchesSelection?<div className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-3"><div className="flex items-start gap-2"><MapPin className="mt-0.5 h-4 w-4 shrink-0 text-blue-700"/><div><p className="text-xs font-bold text-blue-950">Ready for automatic Local Hub analysis</p><p className="mt-1 text-[11px] leading-4 text-blue-900">The system will read every customer address, identify the Taluk and district, match the registered active Local Hub, verify capacity, and split the orders by hub.</p></div></div><p className="mt-3 rounded-lg border border-blue-100 bg-white px-3 py-2 text-[10px] leading-4 text-blue-900">Use the single primary action below to analyze the selected orders. The button will change to Confirm &amp; Dispatch after every hub group has a partner and vehicle.</p></div>:
              <div className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-xs font-bold text-slate-900">Automatic analysis completed</p><p className="text-[10px] text-slate-600">{localHubBatchMatchedCount} of {selectedDispatchOrders.length} orders matched into {localHubBatchGroups.length} Local Hub group(s).</p></div><Button type="button" size="sm" variant="outline" className="h-8 text-[10px]" disabled={!!busy} onClick={()=>void resolveSelectedLocalHubBatch(eligibleSelectedDispatchOrders)}><RefreshCw className="mr-1.5 h-3 w-3"/>Recalculate</Button></div>
                {localHubBatchResolution.error&&<div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-[10px] leading-4 text-rose-900"><p className="font-bold">Automatic Local Hub analysis failed</p><p className="mt-1">{String(localHubBatchResolution.error)}</p></div>}
                {localHubPartnersQuery.isError&&<div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-[10px] text-rose-900">Approved pickup partners could not be loaded: {String(localHubPartnersQuery.error)}</div>}
                {localHubPartnersQuery.isLoading&&<p className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[10px] text-blue-900">Loading approved pickup-team members and their vehicle capacities…</p>}
                {localHubBatchGroups.map((group:any,index:number)=>{
                  const hubId=String(group.hubId||"");
                  const selectedPartnerId=localHubBatchPartnerByGroup[hubId]||"";
                  const eligibleTeams=localHubBatchEligibleTeams(group);
                  const team=eligibleTeams.find((entry:any)=>entry.id===selectedPartnerId);
                  const distances=(group.orders||[]).map((order:any)=>Number(order.distanceKm)).filter((distance:number)=>Number.isFinite(distance)&&distance>=0);
                  const averageDistance=distances.length?distances.reduce((sum:number,d:number)=>sum+d,0)/distances.length:null;
                  return <section key={hubId||index} className="overflow-hidden rounded-xl border border-emerald-200">
                    <div className="flex flex-wrap items-center justify-between gap-2 bg-emerald-50 px-3 py-2.5">
                      <div className="flex min-w-0 items-center gap-2"><Warehouse className="h-4 w-4 shrink-0 text-emerald-800"/><div className="min-w-0"><p className="truncate text-xs font-bold text-emerald-950">Group {index+1} · {group.hubName||"Local Hub"}</p><p className="text-[10px] text-emerald-800">Taluk / service match: {group.matchLabel||"Same-district eligible hub"} · District: {group.hubDistrict||"Not provided"}</p></div></div>
                      <Badge className="border-0 bg-emerald-700 text-white">{(group.orders||[]).length} orders</Badge>
                    </div>
                    <div className="space-y-2 p-3">
                      <div className="grid grid-cols-2 gap-2 text-[10px] sm:grid-cols-3">
                        <div className="rounded-md bg-slate-50 p-2"><p className="text-slate-500">Total quantity</p><p className="font-bold text-slate-900">{Number(group.totalQuantity||0).toLocaleString()} kg</p></div>
                        <div className="rounded-md bg-slate-50 p-2"><p className="text-slate-500">Customer → Hub</p><p className="font-bold text-slate-900">{averageDistance===null?"Not calculated":averageDistance.toFixed(1)+" km avg."}</p></div>
                        <div className="rounded-md bg-slate-50 p-2"><p className="text-slate-500">Available capacity</p><p className="font-bold text-slate-900">{Number(group.availableCapacityBeforeSelection||0).toLocaleString()} kg</p></div>
                      </div>
                      <div className="overflow-x-auto rounded-lg border border-slate-200"><table className="w-full min-w-[450px] text-left text-[10px]"><thead className="bg-slate-50 text-slate-500"><tr><th className="px-2 py-2">Order ID</th><th className="px-2 py-2">Customer</th><th className="px-2 py-2">Taluk</th><th className="px-2 py-2">Qty.</th><th className="px-2 py-2">Hub distance</th></tr></thead><tbody className="divide-y divide-slate-100">{(group.orders||[]).map((order:any)=> <tr key={order.orderId}><td className="px-2 py-2 font-semibold text-slate-800">{order.orderNumber||order.orderId}</td><td className="px-2 py-2">{order.customerName||"Customer"}</td><td className="px-2 py-2">{order.taluk||"Not provided"}</td><td className="px-2 py-2 font-semibold">{Number(order.quantity||0).toLocaleString()} kg</td><td className="px-2 py-2">{Number.isFinite(Number(order.distanceKm))?Number(order.distanceKm).toFixed(1)+" km":"—"}</td></tr>)}</tbody></table></div>
                      <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(130px,0.55fr)]">
                        <label className="block text-[10px] font-bold text-slate-800">Approved Pickup Partner &amp; Vehicle <span className="text-rose-600">*</span><select aria-label={"Pickup partner for "+group.hubName} className="mt-1.5 h-10 w-full rounded-lg border border-slate-300 bg-white px-2.5 text-xs font-normal" value={selectedPartnerId} onChange={event=>setLocalHubBatchPartnerByGroup(old=>({...old,[hubId]:event.target.value}))}><option value="">{localHubPartnersQuery.isLoading?"Loading pickup team…":eligibleTeams.length?"Select partner with sufficient capacity":"No approved pickup team member has enough registered capacity"}</option>{eligibleTeams.map((item:any)=><option key={item.id} value={item.id}>{item.name} · {item.vehicleNumber||item.vehicle} ({item.capacity} kg) · {item.isVerified?"Verified":"Unverified"} · {item.isAvailable?"Available":"Inactive/offline"}</option>)}</select></label>
                        <div className="rounded-lg border border-blue-100 bg-blue-50 px-3 py-2"><p className="text-[9px] text-blue-700">Selected vehicle</p><p className="mt-1 text-xs font-bold text-blue-950">{team?(team.vehicleNumber||team.vehicle):"Not selected"}</p><p className="mt-1 text-[9px] text-blue-800">{team?Number(team.capacity||0).toLocaleString()+" kg capacity":"Choose a partner above"}</p></div>
                      </div>
                      {team&&<p className="rounded-md bg-emerald-50 px-2.5 py-2 text-[10px] font-medium text-emerald-800"><CheckCircle2 className="mr-1 inline h-3.5 w-3.5"/>Partner has sufficient registered capacity for this Local Hub group.</p>}
                      {!eligibleTeams.length&&<p className="rounded-md bg-amber-50 px-2.5 py-2 text-[10px] text-amber-900">No approved pickup team member has enough registered vehicle capacity for {Number(group.totalQuantity||0)} kg.</p>}
                    </div>
                  </section>;
                })}
                {localHubBatchUnresolved.length>0&&<section className="rounded-xl border border-amber-200 bg-amber-50 p-3"><p className="text-xs font-bold text-amber-950">Orders requiring attention ({localHubBatchUnresolved.length})</p><div className="mt-2 space-y-2">{localHubBatchUnresolved.map((order:any,index:number)=><div key={String(order.orderId||index)} className="rounded-lg border border-amber-100 bg-white px-3 py-2"><p className="text-[11px] font-bold text-slate-900">{order.orderNumber||order.orderId||"Selected order"}</p><p className="mt-0.5 text-[10px] text-slate-600">Taluk: {order.taluk||"Not available"} · Locality: {order.locality||"Not available"} · District: {order.district||"Not available"} · PIN: {order.pincode||"Not available"}</p>{order.warehouseDistrict&&<p className="mt-0.5 text-[10px] text-slate-600">Current warehouse district: {order.warehouseDistrict}</p>}<p className="mt-1 text-[10px] leading-4 text-amber-900">{order.reason||"No eligible Local Hub was found."}</p></div>)}</div></section>}
                {localHubBatchFullyResolved&&<div className="flex items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2"><p className="text-[11px] font-bold text-emerald-950">All {localHubBatchMatchedCount} orders are grouped. Assign a partner and vehicle to every group.</p><Badge className="border-0 bg-emerald-700 text-white">{localHubBatchGroups.length} groups</Badge></div>}
                {!localHubBatchFullyResolved&&<p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[10px] leading-4 text-amber-900">Dispatch is locked until every selected order has a valid Local Hub destination. Resolve the unmatched orders, then recalculate the batch.</p>}
                {localHubBatchResult&&<section className="space-y-2 rounded-xl border border-emerald-200 bg-emerald-50/60 p-3"><div className="flex items-center gap-2"><CheckCircle2 className="h-5 w-5 text-emerald-700"/><p className="text-xs font-bold text-emerald-950">Transfer assignment result</p></div>{(localHubBatchResult.successfulGroups||[]).map((group:any)=><div key={group.hubId} className="rounded-lg border border-emerald-100 bg-white p-2.5"><p className="text-[11px] font-bold text-emerald-950">{group.hubName} · {group.orderCount} orders</p><p className="mt-1 text-[10px] text-slate-700">Partner: {group.partnerName} · Vehicle: {group.vehicle}</p><p className="mt-0.5 text-[10px] text-slate-600">Dispatch authorized: {group.authorizedOrderCount}/{group.orderCount}</p></div>)}{(localHubBatchResult.failures||[]).map((failure:any,index:number)=><p key={index} className="rounded-lg border border-rose-100 bg-white px-2.5 py-2 text-[10px] text-rose-800">{failure.hubName}: {failure.reason}</p>)}<Button type="button" size="sm" variant="outline" className="w-full" onClick={()=>void refresh()}><RefreshCw className="mr-1.5 h-3 w-3"/>Refresh transfer status</Button></section>}

              </div>}
            </section>}
          {(()=>{const routes=[...new Set(selectedDispatchOrders.map((o:any)=>o.route))];const stages=[...new Set(selectedDispatchOrders.map((o:any)=>o.dispatchStatus))];const routeLabel=routes.length===1?(ROUTES.find(r=>r.key===routes[0])?.label||"Route"): "Multiple routes";const statusLabel=stages.length===1?stages[0]:"Mixed statuses";const next=routes.length!==1?"Process orders through their individual route workflows":routes[0]==="nearby"?"Publish directly to eligible delivery partners; first acceptance claims the order":routes[0]==="same_district"?"Continue through the local-hub route":routes[0]==="inter_district"?(selectedDispatchOrders.every((o:any)=>o.currentWarehouseRole==="destination"&&destinationLegStatus(o)==="received_at_destination")?(selectedDispatchOrders.some((o:any)=>norm(o.localHubTransferStatus)==="awaiting_team_assignment")?"Assign local-hub pickup team":"Create local-hub transfer, then assign pickup team"):"Process destination warehouse transfer"):routes[0]==="multi_warehouse"?"Complete warehouse consolidation":"Review route prerequisites";return <div className="grid grid-cols-1 gap-2 rounded-xl border border-emerald-100 bg-emerald-50/70 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs"><span className="text-slate-600"><Route className="mr-1.5 inline h-4 w-4 text-emerald-700"/>Selected route groups</span><span className="font-semibold text-slate-900">{routeLabel}</span></div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">{routes.map((route:any)=>{const count=selectedDispatchOrders.filter((o:any)=>o.route===route).length;const label=ROUTES.find(r=>r.key===route)?.label||"Other route";return <div key={route} className="rounded-lg border border-emerald-100 bg-white px-2.5 py-2"><p className="text-[10px] leading-4 text-slate-600">{label}</p><p className="mt-0.5 text-sm font-bold text-slate-900">{count} order{count===1?"":"s"}</p></div>;})}</div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-emerald-100 pt-2 text-xs"><span className="text-slate-600"><CheckCircle2 className="mr-1.5 inline h-4 w-4 text-emerald-700"/>Current status</span><span className="font-semibold text-slate-900">{statusLabel}</span></div>
            <div className="border-t border-emerald-100 pt-2"><p className="text-[10px] font-bold uppercase tracking-wide text-slate-500">Next operation</p><p className="mt-1 text-sm font-semibold text-slate-900">{next}</p><p className="mt-1 text-[11px] leading-4 text-slate-600">Each selected order is processed using its own route and workflow. Orders that need location, route or readiness corrections are reported separately.</p></div>
          </div>;})()}

          <Button size="lg" className="h-12 w-full bg-emerald-700 text-sm font-bold text-white shadow-sm hover:bg-emerald-800" disabled={!!busy||!eligibleSelectedDispatchOrders.length} onClick={()=>{const b2bSelected=eligibleSelectedDispatchOrders.filter((o:any)=>o.isB2BDeliveryGroup);if(b2bSelected.length){if(b2bSelected.length!==1||eligibleSelectedDispatchOrders.length!==1){toast.error("Process a B2B business delivery group separately from other route selections.");return;}void dispatchB2BBusinessDelivery(b2bSelected[0].b2bDeliveryGroup);return;}const allInterDistrict=eligibleSelectedDispatchOrders.length>0&&eligibleSelectedDispatchOrders.every((o:any)=>o.route==="inter_district");if(allInterDistrict){if(selectedInterDistrictOrders.length)openTransferPartnerAssignment(selectedInterDistrictOrders);else toast("Selected Inter-District orders are already assigned, in transit, or completed. Check their current transfer status.",{icon:"ℹ️"});return;}if(isMultiSameDistrictSelection){if(!localHubBatchMatchesSelection){void resolveSelectedLocalHubBatch(eligibleSelectedDispatchOrders);return;}setLocalHubBatchDialogOpen(true);return;}void bulkProcessSelected();}}><Truck className="mr-2 h-5 w-5"/>{isMultiSameDistrictSelection?(busy==="resolve-local-hub-groups"?"Analyzing Local Hubs…":busy==="confirm-local-hub-batch"?"Assigning & authorizing…":localHubBatchFullyAuthorized?"View Transfer Results":localHubBatchResult?"Review Transfer Results":!localHubBatchMatchesSelection?"Process Transfer (Auto Local Hub)":"Assign Pickup Partners by Local Hub"):eligibleSelectedDispatchOrders.length?"Process "+eligibleSelectedDispatchOrders.length+" Ready Orders":"No Ready Orders Selected"}<ArrowRight className="ml-2 h-4 w-4"/></Button>
          {blockedSelectedDispatchOrders.length>0&&<p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-4 text-amber-900">{blockedSelectedDispatchOrders.length} selected order(s) cannot be dispatched yet. Their checkboxes are disabled until their status becomes Ready for Dispatch and required receipt/route checks pass.</p>}
          {selectedDispatchOrders.length>1&&<p className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] leading-4 text-blue-900">Multiple orders are selected. Use the batch Process button above. Individual order action buttons are hidden here to prevent duplicate or conflicting processing.</p>}
          {localHubBatchDialogOpen&&<div className="fixed inset-0 z-[110] flex items-center justify-center bg-slate-950/55 p-3 sm:p-6">
            <section role="dialog" aria-modal="true" aria-labelledby="local-hub-batch-title" className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-emerald-700 bg-white shadow-2xl">
              <header className="flex items-center justify-between gap-4 border-b border-emerald-100 bg-emerald-50 px-4 py-4 sm:px-5">
                <div className="flex min-w-0 items-center gap-3"><span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-emerald-700 text-white"><Truck className="h-5 w-5"/></span><div className="min-w-0"><h2 id="local-hub-batch-title" className="text-base font-bold text-slate-950 sm:text-lg">Assign Pickup Partners by Local Hub</h2><p className="mt-1 text-xs text-slate-600">Orders are grouped by their Taluk-matched Local Hub. Choose one approved partner and vehicle for each group.</p></div></div>
                <div className="flex shrink-0 items-center gap-2"><Badge className="border border-emerald-200 bg-white text-emerald-800">{selectedDispatchOrders.length} orders</Badge><button type="button" aria-label="Close Local Hub assignment dialog" onClick={()=>setLocalHubBatchDialogOpen(false)} className="flex h-9 w-9 items-center justify-center rounded-full text-slate-500 transition hover:bg-white hover:text-slate-900 focus:outline-none focus:ring-2 focus:ring-emerald-500"><X className="h-4 w-4"/></button></div>
              </header>
              <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-5">
                {localHubBatchResolution?.error&&<div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-sm text-rose-900"><p className="font-semibold">Local Hub analysis failed</p><p className="mt-1">{String(localHubBatchResolution.error)}</p></div>}
                {localHubPartnersQuery.isError&&<div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-xs text-rose-900">Approved pickup partners could not be loaded: {String(localHubPartnersQuery.error)}</div>}
                {localHubPartnersQuery.isLoading&&<p className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs text-blue-900">Loading approved pickup-team members and their vehicle capacities…</p>}
                {localHubBatchGroups.map((group:any,index:number)=>{
                  const hubId=String(group.hubId||"");
                  const selectedPartnerId=localHubBatchPartnerByGroup[hubId]||"";
                  const eligibleTeams=localHubBatchEligibleTeams(group);
                  const team=eligibleTeams.find((entry:any)=>entry.id===selectedPartnerId);
                  return <section key={hubId||index} className="overflow-hidden rounded-xl border border-emerald-200">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-100 bg-emerald-50 px-4 py-3"><div className="min-w-0"><h3 className="truncate text-sm font-bold text-emerald-950">{group.hubName||"Local Hub"}</h3><p className="mt-1 text-xs text-emerald-800">{group.matchLabel||"Taluk match"} · {group.hubDistrict||"District not provided"} · {Number(group.totalQuantity||0).toLocaleString()} kg</p></div><Badge className="border-0 bg-emerald-700 text-white">{(group.orders||[]).length} orders</Badge></div>
                    <div className="overflow-x-auto p-3"><table className="w-full min-w-[440px] text-left text-xs"><thead className="bg-slate-50 text-slate-600"><tr><th className="px-3 py-2">Order</th><th className="px-3 py-2">Customer</th><th className="px-3 py-2">Taluk</th><th className="px-3 py-2">Quantity</th></tr></thead><tbody className="divide-y divide-slate-100">{(group.orders||[]).map((order:any)=><tr key={order.orderId}><td className="px-3 py-2 font-semibold text-slate-900">{order.orderNumber||order.orderId}</td><td className="px-3 py-2">{order.customerName||"Customer"}</td><td className="px-3 py-2">{order.taluk||"Not provided"}</td><td className="px-3 py-2 font-medium">{Number(order.quantity||0).toLocaleString()} kg</td></tr>)}</tbody></table></div>
                    <div className="grid gap-3 border-t border-slate-200 bg-slate-50/70 p-4 sm:grid-cols-[minmax(0,1fr)_minmax(180px,0.55fr)]">
                      <label className="block text-xs font-semibold text-slate-800">Approved Pickup Partner &amp; Vehicle <span className="text-rose-600">*</span><select aria-label={"Pickup partner for "+group.hubName} className="mt-1.5 h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-xs font-normal" value={selectedPartnerId} onChange={event=>setLocalHubBatchPartnerByGroup(old=>({...old,[hubId]:event.target.value}))}><option value="">{localHubPartnersQuery.isLoading?"Loading pickup team…":eligibleTeams.length?"Select partner with sufficient capacity":"No approved pickup partner has sufficient capacity"}</option>{eligibleTeams.map((item:any)=><option key={item.id} value={item.id}>{item.name} · {item.vehicleNumber||item.vehicle} ({item.capacity} kg) · {item.isVerified?"Verified":"Unverified"} · {item.isAvailable?"Available":"Inactive/offline"}</option>)}</select></label>
                      <div className="rounded-lg border border-blue-100 bg-blue-50 px-3 py-2"><p className="text-[10px] text-blue-700">Selected vehicle</p><p className="mt-1 text-sm font-bold text-blue-950">{team?(team.vehicleNumber||team.vehicle):"Not selected"}</p><p className="mt-1 text-[10px] text-blue-800">{team?Number(team.capacity||0).toLocaleString()+" kg capacity":"Choose a partner above"} · Group requires {Number(group.totalQuantity||0).toLocaleString()} kg</p></div>
                      {!eligibleTeams.length&&<p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900 sm:col-span-2">No approved pickup partner has enough registered capacity for this Local Hub group.</p>}
                    </div>
                  </section>;
                })}
                {localHubBatchUnresolved.length>0&&<section className="rounded-xl border border-amber-200 bg-amber-50 p-4"><h3 className="text-sm font-bold text-amber-950">Orders needing attention ({localHubBatchUnresolved.length})</h3><div className="mt-2 space-y-2">{localHubBatchUnresolved.map((order:any,index:number)=><div key={String(order.orderId||index)} className="rounded-lg border border-amber-100 bg-white px-3 py-2 text-xs"><p className="font-semibold text-slate-900">{order.orderNumber||order.orderId||"Selected order"}</p><p className="mt-1 text-slate-600">Taluk: {order.taluk||"Not available"} · Locality: {order.locality||"Not available"} · District: {order.district||"Not available"}</p><p className="mt-1 text-amber-900">{order.reason||"No eligible Local Hub was found."}</p></div>)}</div></section>}
                {localHubBatchGroups.length===0&&!localHubBatchResolution?.error&&<p className="rounded-lg border border-blue-200 bg-blue-50 p-4 text-sm text-blue-900">Analyzing selected orders and finding their registered Local Hubs…</p>}
                {localHubBatchResult&&<section className="rounded-xl border border-emerald-200 bg-emerald-50 p-4"><h3 className="text-sm font-bold text-emerald-950">Transfer assignment results</h3><div className="mt-2 space-y-2">{(localHubBatchResult.successfulGroups||[]).map((group:any)=><div key={group.hubId} className="rounded-lg border border-emerald-100 bg-white p-3 text-xs"><p className="font-semibold text-emerald-950">{group.hubName} · {group.orderCount} orders</p><p className="mt-1 text-slate-700">Partner: {group.partnerName} · Vehicle: {group.vehicle}</p><p className="mt-1 text-slate-600">Dispatch authorized: {group.authorizedOrderCount}/{group.orderCount}</p></div>)}{(localHubBatchResult.failures||[]).map((failure:any,index:number)=><p key={index} className="rounded-lg border border-rose-100 bg-white p-3 text-xs text-rose-800">{failure.hubName}: {failure.reason}</p>)}</div></section>}
              </div>
              <footer className="flex flex-col-reverse gap-2 border-t border-slate-200 bg-slate-50 px-4 py-3 sm:flex-row sm:justify-between sm:px-5">
                <Button type="button" variant="outline" disabled={!!busy} onClick={()=>void resolveSelectedLocalHubBatch(eligibleSelectedDispatchOrders)}><RefreshCw className="mr-2 h-4 w-4"/>Recalculate</Button>
                <div className="flex gap-2"><Button type="button" variant="outline" onClick={()=>setLocalHubBatchDialogOpen(false)}>Close</Button>{!localHubBatchResult&&<Button type="button" className="bg-emerald-700 text-white hover:bg-emerald-800" disabled={!!busy||!localHubBatchFullyResolved||!localHubBatchPartnersComplete} onClick={()=>void confirmAutoLocalHubBatch()}>{busy==="confirm-local-hub-batch"?"Assigning & dispatching…":"Confirm & Dispatch "+localHubBatchMatchedCount+" Orders"}<ArrowRight className="ml-2 h-4 w-4"/></Button>}</div>
              </footer>
            </section>
          </div>}
          {transferPreparationOpen&&<div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/50 p-3 sm:p-6">
            <div role="dialog" aria-modal="true" aria-labelledby="transfer-dialog-title" className="max-h-[92vh] w-full max-w-5xl overflow-y-auto rounded-2xl border border-emerald-700 bg-white shadow-2xl">
              <div className="flex items-center justify-between gap-4 border-b border-slate-200 bg-emerald-50 px-5 py-4">
                <div className="flex min-w-0 items-center gap-3">
                  <span className="rounded-xl bg-emerald-700 p-3 text-white"><Truck className="h-6 w-6"/></span>
                  <div><h3 id="transfer-dialog-title" className="text-lg font-bold text-slate-950">Assign Transfer Partner</h3><p className="mt-1 text-xs text-slate-600">Group selected orders by destination warehouse, then choose an approved partner and vehicle.</p></div>
                </div>
                <div className="flex shrink-0 items-center gap-3"><Badge className="border border-emerald-200 bg-white px-3 py-2 text-emerald-800">Selected Orders: {selectedInterDistrictOrders.length}</Badge><button type="button" aria-label="Close transfer partner assignment" title="Close" onClick={()=>setTransferPreparationOpen(false)} className="flex h-9 w-9 items-center justify-center rounded-full text-slate-500 transition hover:bg-white hover:text-slate-900 focus:outline-none focus:ring-2 focus:ring-emerald-500"><X className="h-4 w-4"/></button></div>
              </div>
              <div className="space-y-4 p-4 sm:p-5">
                <div className="rounded-xl border border-blue-100 bg-blue-50/60 p-3 text-xs leading-5 text-blue-900">Orders are grouped by the customer's delivery district. Only groups with exactly one active destination warehouse can be assigned. Other orders remain unchanged and can be processed after their warehouse is configured.</div>
                {transferPreparationGroups.map((group:any)=>{
                  const teamId=transferTeamByGroup[group.key]||"";
                  const eligibleTeams=teams.filter((team:any)=>Number(team.capacity||0)>=group.quantity);
                  const selectedTeam=eligibleTeams.find((team:any)=>team.id===teamId);
                  return <section key={group.key} className="overflow-hidden rounded-xl border border-slate-200">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-100 bg-emerald-50/70 px-4 py-3">
                      <div><h4 className="text-sm font-bold text-slate-950">{group.name}</h4><p className="mt-1 text-xs text-slate-600">{group.items.length} order(s) · {group.quantity.toLocaleString()} kg total</p></div>
                      <Badge className={"border-0 "+(group.warehouseMatchCount===1?"bg-emerald-100 text-emerald-800":"bg-rose-100 text-rose-800")}>{group.warehouseMatchCount===1?"Active destination warehouse":"Cannot process"}</Badge>
                    </div>
                    {group.warehouseMatchCount!==1&&<p className="mx-3 mt-3 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-800">{destinationWarehousesQuery.isLoading?"Checking active warehouses for this district…":group.warehouseMatchCount>1?"More than one active warehouse is registered in this district. Keep exactly one active destination warehouse before assigning a partner.":"There is no active warehouse serving this delivery district. Configure an active destination warehouse before assigning a partner."}</p>}
                    <div className="overflow-x-auto p-3">
                      <table className="w-full min-w-[680px] border-collapse text-left text-xs">
                        <thead><tr className="bg-slate-50 text-slate-700"><th className="border border-slate-200 px-3 py-2">#</th><th className="border border-slate-200 px-3 py-2">Order Number</th><th className="border border-slate-200 px-3 py-2">Customer / Buyer</th><th className="border border-slate-200 px-3 py-2">Products</th><th className="border border-slate-200 px-3 py-2">Quantity</th><th className="border border-slate-200 px-3 py-2">Delivery District</th></tr></thead>
                        <tbody>{group.items.map((o:any,index:number)=><tr key={o.source+":"+o.id} className="odd:bg-white even:bg-slate-50/50"><td className="border border-slate-200 px-3 py-2">{index+1}</td><td className="border border-slate-200 px-3 py-2 font-semibold text-slate-900">{o.orderNumber}</td><td className="border border-slate-200 px-3 py-2">{o.customerName}</td><td className="border border-slate-200 px-3 py-2">{o.itemSummary}</td><td className="border border-slate-200 px-3 py-2 font-semibold">{o.quantitySummary}</td><td className="border border-slate-200 px-3 py-2">{o.district}</td></tr>)}</tbody>
                      </table>
                    </div>
                    <div className="grid gap-3 border-t border-slate-200 bg-slate-50/60 p-4 md:grid-cols-[minmax(220px,1fr)_repeat(2,minmax(120px,0.42fr))]">
                      <div><label htmlFor={"transfer-team-"+group.key} className="mb-1.5 block text-xs font-semibold text-slate-800">Transfer Partner <span className="text-rose-600">*</span></label>{group.warehouseMatchCount===1&&group.warehouse?<select id={"transfer-team-"+group.key} aria-label={"Transfer partner for "+group.name} className="h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-xs" value={teamId} onChange={e=>setTransferTeamByGroup(v=>({...v,[group.key]:e.target.value}))}><option value="">{eligibleTeams.length?"Select approved partner with sufficient capacity":"No approved partner has sufficient capacity"}</option>{eligibleTeams.map((team:any)=><option key={team.id} value={team.id}>{team.name} ({team.vehicleNumber||team.vehicle})</option>)}</select>:<div aria-disabled="true" className="flex h-10 items-center rounded-lg border border-slate-200 bg-slate-100 px-3 text-xs text-slate-500">{destinationWarehousesQuery.isLoading?"Checking destination warehouse…":"Partner assignment unavailable until one active destination warehouse is configured."}</div>}</div>
                      <div className="rounded-lg border border-emerald-100 bg-emerald-50 px-3 py-2"><p className="text-[10px] text-emerald-800">Vehicle / Capacity</p><p className="mt-1 text-xs font-bold text-emerald-950">{selectedTeam?selectedTeam.vehicleNumber||selectedTeam.vehicle:"Select a partner"}</p>{selectedTeam&&<p className="mt-0.5 text-[10px] text-emerald-800">{Number(selectedTeam.capacity).toLocaleString()} kg available</p>}</div>
                      <div className="rounded-lg border border-blue-100 bg-blue-50 px-3 py-2"><p className="text-[10px] text-blue-800">Transfer Quantity</p><p className="mt-1 text-xs font-bold text-blue-950">{group.quantity.toLocaleString()} kg</p><p className="mt-0.5 text-[10px] text-blue-800">Capacity required for this group</p></div>
                      {group.warehouseMatchCount===1&&group.warehouse&&!eligibleTeams.length&&<p className="text-xs text-amber-800 md:col-span-3">No approved transfer partner has enough registered capacity for this group.</p>}
                    </div>
                  </section>;
                })}
                <div className="flex flex-col gap-3 border-t border-slate-100 pt-4 sm:flex-row sm:items-center sm:justify-between">
                  <div className="rounded-lg border border-emerald-100 bg-emerald-50 px-4 py-3 text-xs text-emerald-950"><p className="font-bold">Transfer Summary</p><p className="mt-1">Assignable warehouses: {assignableTransferGroups.length} <span className="mx-2">|</span> Orders to assign: {assignableTransferOrders.length} <span className="mx-2">|</span> Total Quantity: {assignableTransferOrders.reduce((sum:number,o:any)=>sum+orderQuantity(o),0).toLocaleString()} kg</p>{unassignableTransferGroups.length>0&&<p className="mt-1 text-amber-800">{unassignableTransferGroups.reduce((sum:number,group:any)=>sum+group.items.length,0)} order(s) without one active destination warehouse will be skipped.</p>}</div>
                  <div className="flex flex-col-reverse gap-2 sm:flex-row"><Button type="button" variant="outline" onClick={()=>setTransferPreparationOpen(false)}>Cancel</Button><Button type="button" className="bg-emerald-700 text-white hover:bg-emerald-800" disabled={!!busy||destinationWarehousesQuery.isLoading||teamsQuery.isLoading||!assignableTransferGroups.length||assignableTransferGroups.some((g:any)=>!transferTeamByGroup[g.key]||!teams.some((t:any)=>t.id===transferTeamByGroup[g.key]&&Number(t.capacity||0)>=g.quantity))} onClick={assignSelectedTransferTeams}>{busy==="assign-transfer-groups"?"Assigning partners…":<><Truck className="mr-2 h-4 w-4"/>Confirm Partner Assignment</>}</Button></div>
                </div>
              </div>
            </div>
          </div>}
          <div className="flex items-start gap-2 rounded-lg bg-slate-50 px-3 py-2.5 text-[11px] leading-4 text-slate-600"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700"/>Each order is validated individually. Orders needing attention are reported without stopping eligible orders.</div>
          {selectedDispatchOrders.some((o:any)=>!isBulkEligible(o))&&<div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[11px] leading-4 text-amber-900"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0"/>Review required orders before processing. Orders with missing route details, receipt confirmation or required assignments will be flagged.</div>}
        </div>}
        {selectedKey&&selected&&<div id="dispatch-order-details" className="overflow-hidden rounded-xl border border-emerald-200 bg-white shadow-sm">
          <div className="flex items-center justify-between gap-2 border-b border-emerald-100 bg-emerald-50/80 px-3 py-3"><div className="flex min-w-0 items-center gap-2"><span className="rounded-lg bg-emerald-100 p-2 text-emerald-700"><Package className="h-4 w-4"/></span><div className="min-w-0"><p className="text-sm font-bold text-emerald-950">Order Details</p><p className="text-[11px] text-emerald-800">Inspect the route, address and readiness before dispatch.</p></div></div><div className="flex shrink-0 items-center gap-2">{selectedOrders[selectedKey]&&<Badge className="bg-emerald-700 text-white">Selected for dispatch</Badge>}<Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-[11px] text-slate-600" onClick={()=>{setSelectedKey("");clearSelectedOrders();}}>Clear</Button></div></div>
          <div className="space-y-3 p-3">
          <div className="flex items-center justify-between gap-2"><div className="min-w-0"><p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Next operation</p><p className="mt-0.5 truncate text-sm font-bold text-slate-900">{selected.orderNumber}</p></div><Badge className="shrink-0 border-0 bg-emerald-100 text-emerald-800">Route: {selected.route==="nearby"?"Nearby Direct Delivery":selected.route==="same_district"?"Same-District Delivery":selected.route==="inter_district"?"Inter-District Transfer":selected.route==="multi_warehouse"?"Multi-Warehouse":selected.route==="business_delivery"?"B2B Business Delivery":selected.route==="route_review"?"Route Review":"Location Needed"}</Badge></div><div className="mb-3 flex items-center justify-between"><span className="text-[11px] text-slate-500">{selected.source==="farmer"?"Farmer order":"Warehouse order"}</span><Badge variant="outline">{selected.dispatchStatus}</Badge></div>
          {selected.route!=="route_review"&&<div className="mb-3 rounded-lg border border-slate-200 bg-white px-3 py-2 text-[11px] text-slate-600"><span className="font-semibold text-slate-800">{selected.customerName}</span> · {selected.district} · {selected.itemSummary} · {selected.quantitySummary}</div>}
          {selected.route!=="route_review"&&(()=>{const address=selected.deliveryAddress||selected.shippingAddress||selected.customerAddress||{};const locality=firstText(address.locality,address.area,address.village,address.town,address.city,address.municipality,selected.deliveryLocality,selected.deliveryVillage,selected.deliveryTown,selected.deliveryCity);const district=firstText(address.district,address.districtName,address.city,selected.destinationDistrict,selected.deliveryDistrict,selected.customerDistrict,selected.district);const pin=firstText(address.postalCode,address.pinCode,address.pincode,address.zipCode,address.zip,selected.deliveryPincode);const point=orderDestinationPoint(selected);return <section className="mb-3 overflow-hidden rounded-xl border border-blue-200 bg-blue-50/60"><div className="flex items-center justify-between gap-2 border-b border-blue-100 px-3 py-2"><div className="flex items-center gap-2"><MapPin className="h-4 w-4 text-blue-700"/><p className="text-[11px] font-bold text-blue-950">Customer Delivery Address</p></div><Badge className="border-0 bg-blue-100 text-[9px] text-blue-800">Current</Badge></div><div className="space-y-2 px-3 py-2.5"><p className="break-words text-xs font-medium leading-5 text-slate-900">{getDeliveryAddress(selected)||"Delivery address not provided"}</p><div className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-slate-600">{locality&&<span><strong className="text-slate-800">Locality / City:</strong> {String(locality)}</span>}{district&&<span><strong className="text-slate-800">District:</strong> {String(district)}</span>}{pin&&<span><strong className="text-slate-800">PIN:</strong> {String(pin)}</span>}{point&&<span><strong className="text-slate-800">Coordinates:</strong> {point.lat.toFixed(5)}, {point.lng.toFixed(5)}</span>}</div>{!getDeliveryAddress(selected)&&<p className="rounded-md bg-amber-50 px-2 py-1.5 text-[10px] text-amber-800">This order has no saved delivery address. Dispatch remains blocked until the address is corrected in the order record.</p>}</div></section>})()}
          {selected.route!=="route_review"&&<section className="mb-3 rounded-xl border border-slate-200 bg-white p-3">
            <div className="mb-2 flex items-center justify-between gap-2"><h3 className="text-xs font-bold text-slate-900">Route Operations</h3><span className="text-[10px] font-medium text-slate-500">{selected.routeDistanceKm!=null&&Number.isFinite(Number(selected.routeDistanceKm))?Number(selected.routeDistanceKm).toFixed(1)+" km from current warehouse":"Distance not calculated"}</span></div>
            {selected.source==="farmer"&&selected.currentWarehouseRole==="source"&&selected.farmerReceiptReadyForTransfer!==true&&<div role="alert" className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[10px] leading-4 text-amber-950"><p className="font-bold">Incoming Stock receipt is not ready for Local Hub transfer</p><p className="mt-1">{selected.farmerReceiptBlockReason==="receipt_missing"?"No packed Incoming Stock receipt is linked to this order at this warehouse.":selected.farmerReceiptBlockReason==="receipt_incomplete"?"The physical receipt is incomplete. Confirm arrival and record the full received quantity for every packed product line.":selected.farmerReceiptBlockReason==="quality_pending"?"All required quantities are received, but every packed product line still needs an approved quality result.":"Complete physical receipt and quality approval for every packed product line before dispatch."}</p><p className="mt-1 text-slate-700">Receipt lines: {selected.receivedLineCount||0} / {selected.incomingLineCount||0} verified.</p><a href="/warehouse/incoming" className="mt-1 inline-flex font-semibold text-emerald-800 underline underline-offset-2">Open Incoming Stock to complete receipt</a></div>}
            {selected.source==="farmer"&&selected.currentWarehouseRole!=="source"&&selected.qualityApproved!==true&&<p className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[10px] leading-4 text-amber-900">Waiting for complete physical receipt and approved quality check. Dispatch operations unlock after QC passes.</p>}
            {selected.source==="farmer"&&selected.route==="inter_district"&&selected.physicalReceiptConfirmed!==true&&<div role="alert" className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[10px] leading-4 text-amber-900">Confirm physical receipt for every packed shipment line before assigning a transfer partner. <a href="/warehouse/incoming" className="ml-1 font-semibold text-emerald-800 underline underline-offset-2">Open Incoming Stock</a></div>}
            {selected.source==="warehouse"&&!selected.isB2BDeliveryGroup&&<p className="mb-2 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-2 text-[10px] leading-4 text-blue-900">Warehouse customer orders enter routing after quality approval and packing verification.</p>}
            <ol className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">{ROUTE_OPERATION_STEPS[selected.route].map((step,index)=><li key={step} className="flex min-w-0 items-start gap-2 text-[10px] leading-4 text-slate-700"><span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-[9px] font-bold text-emerald-800">{index+1}</span><span>{step}</span></li>)}</ol>
          </section>}
          {selected.route==="inter_district"&&<div className="rounded-xl border border-blue-200 bg-blue-50/60 p-3"><div className="flex items-center justify-between gap-2"><p className="text-[10px] font-bold uppercase tracking-wide text-blue-900">Destination warehouse</p><Badge className="border-0 bg-blue-100 text-blue-800">Auto-assigned by district</Badge></div>{selected.destinationWarehouseName||selected.eventDestinationWarehouseName?<><p className="mt-1 text-sm font-bold text-slate-900">{selected.destinationWarehouseName||selected.eventDestinationWarehouseName}</p><p className="mt-0.5 text-[11px] text-slate-600">Serving {selected.destinationWarehouseDistrict||selected.destinationDistrict||selected.deliveryDistrict||selected.district}</p>{selected.destinationWarehouseRegionalFallback&&<p className="mt-2 rounded-md bg-amber-50 px-2 py-1.5 text-[10px] text-amber-800">A previous regional fallback was saved. Continuing will re-check the active warehouse for the exact delivery district.</p>}</>:<p className="mt-1 text-[11px] leading-4 text-slate-600">The system will automatically find the active warehouse serving the customer's delivery district when you continue. It will not select an unrelated regional warehouse.</p>}</div>}
          {selected.source==="farmer"&&selected.route==="inter_district"?(()=>{const status=destinationLegStatus(selected);const done=status==="received_at_destination"?5:status==="arrived_at_destination"?4:status==="in_transit"?3:status==="assigned"?2:0;const delivered=selected.dispatchStatus==="Delivered"||["delivered","completed"].includes(norm(selected.orderStatus));const steps=["Identify destination district warehouse","Assign transfer partner & vehicle","Transfer order to destination warehouse"];const current=delivered?3:done>=3?3:done>=2?2:done>=1?1:0;return <section className="mb-3 rounded-xl border border-slate-200 bg-white p-3"><div className="mb-3 flex items-center justify-between gap-2"><div><p className="text-sm font-bold text-slate-900">Inter-District Transfer</p><p className="text-[10px] text-slate-500">Source warehouse → destination district warehouse</p></div><Badge className="border-0 bg-emerald-100 text-emerald-800">{current===3?"Transfer completed": "Step "+Math.min(current+1,3)+" of 3"}</Badge></div><div className="space-y-2">{steps.map((label,i)=>{const complete=i<current;const active=i===current;return <div key={label} className="flex items-start gap-3"><div className={"mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-[11px] font-bold "+(complete?"border-emerald-700 bg-emerald-700 text-white":active?"border-emerald-700 bg-emerald-50 text-emerald-800 ring-2 ring-emerald-100":"border-slate-300 bg-white text-slate-400")}>{complete?<CheckCircle2 className="h-4 w-4"/>:i+1}</div><div className="min-w-0 flex-1 border-b border-slate-100 pb-2"><p className={"text-xs "+(active?"font-bold text-emerald-900":complete?"font-semibold text-slate-700":"text-slate-500")}>{label}</p>{active&&<p className="mt-0.5 text-[10px] text-emerald-700">Current operation</p>}</div></div>})}</div><p className="mt-2 rounded-lg bg-blue-50 px-3 py-2 text-[10px] leading-4 text-blue-800">This route ends when the order is transferred to the single active warehouse serving the customer’s delivery district. No Local Hub operation belongs to this route group.</p></section>})():selected.route!=="route_review"&&(()=>{const transferState=norm(selected.destinationTransferStatus||selected.transferStatus||selected.warehouseTransferStatus||selected.currentStatus);const delivered=selected.dispatchStatus==="Delivered"||["delivered","completed"].includes(transferState);const dispatched=["Dispatched / In Transit","Delivered"].includes(selected.dispatchStatus);const assigned=Boolean(selected.deliveryPartnerId||selected.deliveryJobId||selected.destinationTransferTeamId)||["assigned","in_transit","arrived_at_destination","received_at_destination"].includes(norm(selected.destinationTransferStatus));const current=delivered?3:dispatched?2:assigned?1:0;const labels=["Assign Partner","Plan Route","Dispatch","Deliver"];const description=selected.route==="nearby"?"Publish the delivery request to all eligible partners for direct delivery within 15 km. The first partner to accept gets the order.":selected.route==="same_district"?"Move the order through the configured same-district local-hub route.":selected.route==="multi_warehouse"?"Receive all source portions, complete consolidation and prepare the combined order for delivery.":selected.route==="business_delivery"?"The original B2B portions have already been consolidated. Select an approved delivery partner and dispatch the remaining portions to the business.":selected.route==="route_review"?"Review route configuration and verify delivery eligibility before dispatch.":"Complete the missing source or customer location details before routing.";const heading=selected.route==="nearby"?"Nearby Direct Delivery Process":selected.route==="same_district"?"Same-District Delivery Process":selected.route==="inter_district"?"Inter-District Warehouse Transfer Process":selected.route==="multi_warehouse"?"Multi-Warehouse Consolidation Process":selected.route==="business_delivery"?"B2B Business Delivery Process":selected.route==="route_review"?"Route Review & Correction":"Location Verification Required";return <div className="mb-3"><div className="rounded-xl border border-slate-200 bg-slate-50/70 px-2 py-3"><div className="relative"><div className="absolute left-[12.5%] right-[12.5%] top-4 h-0.5 bg-slate-200"><div className="h-full bg-emerald-600 transition-all" style={{width:(current/3*100)+"%"}}/></div><div className="relative z-10 grid grid-cols-4 gap-1">{labels.map((label,i)=><div key={label} className="flex min-w-0 flex-col items-center text-center"><div className={"flex h-8 w-8 shrink-0 items-center justify-center rounded-full border-2 text-xs font-bold shadow-sm "+(i<current?"border-emerald-700 bg-emerald-700 text-white":i===current?"border-emerald-700 bg-white text-emerald-700 ring-4 ring-emerald-100":"border-slate-300 bg-white text-slate-400")}>{i<current?<CheckCircle2 className="h-4 w-4"/>:i+1}</div><p className="mt-2 max-w-full break-words text-[9px] font-semibold leading-3 text-slate-600 sm:text-[10px]">{label}</p></div>)}</div></div></div><div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3"><div className="flex items-start gap-2"><span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-emerald-100 text-emerald-700"><Truck className="h-5 w-5"/></span><div className="min-w-0"><p className="text-sm font-bold text-slate-900">{heading}</p><p className="mt-0.5 text-xs leading-4 text-slate-600">{description}</p></div></div></div></div>})()}
          {selected.isB2BDeliveryGroup&&(()=>{const group=selected.b2bDeliveryGroup;const teamId=b2bDeliveryPartnerByGroup[group.key]||"";const eligibleTeams=teams.filter((team:any)=>Number(team.capacity||0)>=Number(group.pendingQuantity||0));const inTransit=group.inTransitOrders||[];return <section className="space-y-3 rounded-xl border border-violet-200 bg-violet-50/50 p-3">
            <div><p className="text-sm font-bold text-violet-950">B2B Final Business Delivery</p><p className="mt-1 text-[11px] leading-4 text-violet-800">Consolidation is complete in Order Consolidation. Assign one approved destination-warehouse partner to all remaining portions in this buyer/RFQ group.</p></div>
            <div className="rounded-lg border border-violet-100 bg-white p-2.5"><p className="text-[10px] font-bold uppercase tracking-wide text-slate-500">Consolidated order portions</p>{group.orders.map((order:any)=><div key={order.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 py-2 text-xs"><span className="font-semibold text-slate-800">{order.orderNumber||"B2B order"} · {order.productName||order.items?.[0]?.productName||"Produce"}</span><span className="text-slate-600">{Number(order.packedQuantityKg||order.destinationReceivedQuantityKg||order.quantityKg||order.quantity||0)} kg · {order.isFinalDeliveryInTransit?"In transit":"Ready"}</span></div>)}</div>
            {inTransit.length>0&&<p className="rounded-md border border-blue-200 bg-blue-50 p-2 text-[11px] text-blue-900">{inTransit.length} portion(s) already assigned to {group.alreadyAssignedPartner||"a delivery partner"}; those portions will not be dispatched again.</p>}
            {group.readyOrders.length>0?<><label className="block text-xs font-semibold text-slate-800">Approved delivery partner</label>
              <select className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm" value={teamId} onChange={e=>setB2bDeliveryPartnerByGroup(old=>({...old,[group.key]:e.target.value}))}>
                <option value="">{eligibleTeams.length?"Select team with sufficient vehicle capacity":"No approved team has sufficient capacity for the remaining quantity"}</option>
                {eligibleTeams.map((team:any)=><option key={team.id} value={team.id}>{team.name} · {team.vehicleNumber||team.vehicle} · {team.capacity} kg</option>)}
              </select>
              <label className="block text-xs font-semibold text-slate-800">Delivery notes (optional)</label>
              <Input className="h-10 bg-white" value={b2bDeliveryNotesByGroup[group.key]||""} onChange={e=>setB2bDeliveryNotesByGroup(old=>({...old,[group.key]:e.target.value}))} placeholder="Instructions for the final delivery partner"/>
              <p className="text-[11px] text-slate-600">Remaining quantity: <strong>{group.pendingQuantity} kg</strong>. Destination: {group.destinationWarehouseName}.</p>
              <Button size="lg" className="h-11 w-full bg-emerald-700 font-bold text-white hover:bg-emerald-800" disabled={!!busy||!teamId||!eligibleTeams.some((team:any)=>team.id===teamId)} onClick={()=>dispatchB2BBusinessDelivery(group)}><Truck className="mr-2 h-4 w-4"/>Assign Final Delivery Team &amp; Dispatch</Button>
            </>:<p className="rounded-md border border-blue-200 bg-blue-50 p-2 text-xs text-blue-900">All portions are already assigned to final delivery. Track the partner's delivery progress here.</p>}
          </section>;})()}
          <div className="space-y-2">
            {selected.source==="farmer"&&selected.route==="inter_district"&&<>
              {selected.currentWarehouseRole==="source"&&(!selected.destinationWarehouseId||["","none","not_created"].includes(destinationLegStatus(selected)))&&<div className="space-y-2 rounded-xl border border-blue-200 bg-blue-50 p-3"><p className="text-xs font-semibold text-blue-950">Step 1 · Verify destination warehouse</p><p className="text-[11px] leading-4 text-blue-800">The customer's delivery district must map to exactly one active warehouse before the transfer can proceed.</p><Button size="sm" className="w-full bg-emerald-700 text-white" disabled={!!busy||destinationWarehousesQuery.isLoading} onClick={()=>act(selected,"destination")}>Verify & prepare destination warehouse transfer <ArrowRight className="ml-2 h-4 w-4"/></Button></div>}
              {selected.currentWarehouseRole==="source"&&selected.destinationWarehouseId&&destinationLegStatus(selected)==="awaiting_team_assignment"&&<div className="space-y-2 rounded-xl border border-emerald-200 bg-emerald-50 p-3"><div><p className="text-xs font-bold text-emerald-950">Assign inter-district transfer team</p><p className="mt-0.5 text-[10px] leading-4 text-emerald-800">Choose an approved team and vehicle with enough capacity for {selected.quantitySummary||"this order"}.</p></div><label className="block text-[10px] font-semibold text-slate-700">Approved transfer team & vehicle</label><select aria-label="Approved inter-district transfer team and vehicle" className="h-10 w-full rounded-lg border border-emerald-200 bg-white px-2 text-xs" value={partnerByOrder[selected.id]||""} onChange={e=>setPartnerByOrder(v=>({...v,[selected.id]:e.target.value}))}><option value="">Select approved transfer team</option>{teams.filter((t:any)=>teamCanCarry(t,selected)).map((t:any)=><option key={t.id} value={t.id}>{t.name} · {t.vehicle} · {t.capacity} kg</option>)}</select><p className="rounded-lg bg-white px-2 py-2 text-[10px] text-slate-600">Order quantity: {selected.quantitySummary||orderQuantity(selected)+" kg"} · Team capacity must be sufficient.</p><Button size="sm" className="w-full bg-emerald-700 text-white hover:bg-emerald-800" disabled={!!busy||!partnerByOrder[selected.id]||!teamCanCarry(teams.find((t:any)=>t.id===partnerByOrder[selected.id]),selected)} onClick={()=>act(selected,"assign-transfer")}><Truck className="mr-2 h-4 w-4"/>Assign Transfer Team</Button></div>}
              {selected.currentWarehouseRole==="source"&&destinationLegStatus(selected)==="assigned"&&<div className="space-y-2 rounded-xl border border-emerald-200 bg-emerald-50 p-3"><p className="text-xs font-bold text-emerald-900">Step 3 · Transfer partner assigned</p><p className="text-[11px] leading-4 text-emerald-800">The transfer manifest is ready and the approved partner is assigned. The partner must start the trip from the Delivery Partner login and confirm arrival at the destination district warehouse.</p><p className="rounded-lg bg-white px-2 py-2 text-[10px] text-slate-600">Assigned team: {selected.destinationTransferTeamName||selected.transferTeamName||"Assigned transfer partner"}</p><p className="rounded-lg bg-white px-2 py-2 text-[10px] font-medium text-emerald-800">Waiting for transfer partner to start the route.</p></div>}
              {selected.currentWarehouseRole==="source"&&["in_transit","arrived_at_destination"].includes(destinationLegStatus(selected))&&<div className="rounded-xl border border-blue-200 bg-blue-50 p-3"><p className="text-xs font-bold text-blue-900">{destinationLegStatus(selected)==="in_transit"?"Transfer in transit":"Arrived at destination warehouse"}</p><p className="mt-1 text-[11px] leading-4 text-blue-800">{destinationLegStatus(selected)==="in_transit"?"The assigned transfer partner is transporting the order to the destination district warehouse.":"The destination warehouse must verify the physical order and confirm receipt."}</p></div>}
              
              {selected.currentWarehouseRole==="destination"&&destinationLegStatus(selected)==="received_at_destination"&&<div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3"><p className="text-xs font-bold text-emerald-950">Destination warehouse receipt confirmed</p><p className="mt-1 text-[11px] leading-4 text-emerald-800">The order has been transferred to the single active warehouse serving the customer's delivery district. Inter-District transfer is complete. No Local Hub or final-delivery operation belongs in this route group.</p></div>}
              {selected.currentWarehouseRole!=="source"&&selected.currentWarehouseRole!=="destination"&&<p className="rounded-lg bg-amber-50 p-3 text-[11px] text-amber-800">This operation must be completed by the source or destination district warehouse.</p>}
            </>}
            {selected.source==="farmer"&&selected.route==="same_district"&&<>
              {selectedDispatchOrders.length<=1&&["source","destination"].includes(norm(selected.currentWarehouseRole))&&<FarmerLocalHubSelection order={selected} hubs={hubs} loading={hubsQuery.isLoading} failed={hubsQuery.isError} selectedHubId={getSelectedHubId(selected)} onChange={hubId=>setHubByOrder(v=>({...v,[selected.id]:hubId}))} onDispatch={()=>act(selected,"hub-handoff")} disabled={!!busy||selected.currentWarehouseRole==="source"&&selected.farmerReceiptReadyForTransfer!==true||selected.currentWarehouseRole==="destination"&&selected.dispatchStatus!=="Ready for Dispatch"} pickupTeams={teams.filter((team:any)=>teamCanCarry(team,selected))} selectedPartnerId={partnerByOrder[selected.id]||""} onPartnerChange={partnerId=>setPartnerByOrder(v=>({...v,[selected.id]:partnerId}))} onAssignPartner={()=>act(selected,"assign-hub-team")} />}
              {["assigned","in_transit"].includes(norm(selected.localHubTransferStatus))&&<p className="mt-2 rounded-lg bg-white p-2 text-[11px] text-slate-700">Pickup team assigned. The partner must record arrival before the hub can confirm receipt.</p>}
              {selectedDispatchOrders.length<=1&&norm(selected.localHubTransferStatus)==="arrived_at_hub"&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"hub-receive")}>Confirm local hub receipt</Button>}
              {norm(selected.localHubTransferStatus)==="received"&&<p className="mt-2 rounded-lg bg-white p-2 text-[11px] font-medium text-emerald-800">Hub receipt confirmed. Final delivery job is available.</p>}
            </>}
            {selected.route==="nearby"&&selected.dispatchStatus==="Ready for Dispatch"&&!selected.deliveryPartnerId&&<div className="mt-3 space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/60 p-3">
              <div><p className="text-xs font-bold text-emerald-950">Nearby direct delivery assignment</p><p className="mt-1 text-[11px] leading-4 text-slate-600">Choose an approved delivery partner registered with this Main Warehouse. Pickup partners are shown separately for collection operations and cannot be assigned as the customer's final-mile delivery partner.</p></div>
              <div className="space-y-1"><label className="block text-xs font-semibold text-slate-800">Warehouse delivery partners</label>
                <select aria-label="Select warehouse delivery partner for nearby order" className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-xs" value={partnerByOrder[selected.id]||""} onChange={e=>setPartnerByOrder(v=>({...v,[selected.id]:e.target.value}))}>
                  <option value="">Select delivery partner</option>
                  {warehouseDeliveryPartners.map((partner:any)=><option key={partner.id} value={partner.id}>{partner.name}{partner.phone?" · "+partner.phone:""}{partner.vehicle?" · "+partner.vehicle:""}</option>)}
                </select>
                {warehouseDeliveryPartnersQuery.isLoading&&<p className="text-[10px] text-slate-500">Loading warehouse delivery partners…</p>}
                {!warehouseDeliveryPartnersQuery.isLoading&&!warehouseDeliveryPartners.length&&<p className="text-[10px] text-amber-800">No approved, available delivery partners are registered with this warehouse.</p>}
              </div>
              <div className="rounded-lg border border-slate-200 bg-white p-2"><p className="text-[11px] font-semibold text-slate-800">Pickup partners · {teams.length} approved</p><p className="mt-0.5 text-[10px] text-slate-500">These partners remain available for farm collection and pickup-team operations. Final customer delivery requires a delivery-partner membership.</p>{teams.slice(0,4).map((team:any)=><p key={team.id} className="mt-1 text-[10px] text-slate-600">{team.name} · {team.vehicle} · {team.capacity||"Capacity not recorded"} kg</p>)}</div>
              <Button size="sm" className="w-full bg-emerald-700 text-white hover:bg-emerald-800" disabled={!!busy||!partnerByOrder[selected.id]||warehouseDeliveryPartnersQuery.isLoading} onClick={async()=>{const partnerId=partnerByOrder[selected.id];if(!partnerId)return;setWorking("nearby-partner:"+selected.id);try{await api.put("/warehouse/me/farmer-fulfillment/"+selected.orderId+"/assign-nearby-delivery-partner",undefined,{params:{deliveryPartnerId:partnerId}});toast.success("Nearby delivery partner assigned successfully.");await refresh();}catch(error:any){toast.error(error?.response?.data?.detail||error?.message||"Could not assign nearby delivery partner");}finally{setWorking("");}}}><Truck className="mr-2 h-4 w-4"/>Assign delivery partner and dispatch</Button>
            </div>}
            {selected.source==="farmer"&&selected.route==="nearby"&&selected.nearbyDeliveryPublished&&!selected.deliveryPartnerId&&<div className="mt-2 rounded-lg border border-blue-200 bg-blue-50 p-3"><p className="text-xs font-semibold text-blue-900">Delivery Request Published</p><p className="mt-1 text-[11px] text-blue-800">This legacy request is still open for partner acceptance. Assign a warehouse-owned delivery partner above to switch to manager-directed assignment.</p><p className="mt-1 text-[10px] text-blue-700">{selected.nearbyDeliveryEligiblePartnerCount||"Eligible"} partners notified · First acceptance wins until a manager assigns a partner.</p></div>}
            {selected.source==="farmer"&&selected.route==="multi_warehouse"&&<>
              {selected.canDispatchToConsolidation&&selected.physicalReceiptConfirmed&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"consolidation-dispatch")}>Dispatch source portion to consolidation</Button>}
              {selected.consolidation?.canReceive&&selected.isConsolidationWarehouse&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"consolidation-receive")}>Receive all in-transit portions</Button>}
              {selected.consolidation?.canComplete&&selected.isConsolidationWarehouse&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"consolidation-complete")}>Complete consolidation</Button>}
              {selected.consolidation?.canHandoffLocalHub&&selected.isConsolidationWarehouse&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"consolidation-handoff")}>Send consolidated order to local hub</Button>}
              {selected.isConsolidationWarehouse&&norm(selected.transferStatus)==="hub_handoff_pending"&&!selected.localHubTransferAssigned&&<div className="mt-2 space-y-2"><select aria-label="Consolidation local hub pickup team" className="h-9 w-full rounded-md border bg-white px-2 text-xs" value={partnerByOrder[selected.id]||""} onChange={e=>setPartnerByOrder(v=>({...v,[selected.id]:e.target.value}))}><option value="">Select local-hub pickup team</option>{teams.map((t:any)=><option key={t.id} value={t.id}>{t.name} · {t.vehicle} · {t.capacity} kg</option>)}</select><Button size="sm" className="bg-emerald-700 text-white" disabled={!!busy||!partnerByOrder[selected.id]||!teamCanCarry(teams.find((t:any)=>t.id===partnerByOrder[selected.id]),selected)} onClick={()=>act(selected,"assign-hub-team")}>Assign local-hub pickup team</Button></div>}
              {norm(selected.localHubTransferStatus)==="arrived_at_hub"&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"hub-receive")}>Confirm local hub receipt</Button>}
            </>}
            {selectedDispatchOrders.length<=1&&selected.source==="warehouse"&&selected.route==="same_district"&&(()=>{const recommendation=getRecommendedHub(selected);const candidates=localHubCandidatesForOrder(selected,hubs);const chosen=getSelectedHubId(selected);const selectedPartner=partnerByOrder[selected.id]||"";const eligibleTeams=teams.filter((team:any)=>teamCanCarry(team,selected));return <div className="mt-2 space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3"><div className="flex items-center justify-between gap-2"><p className="text-xs font-semibold text-slate-800">Destination Local Hub</p>{recommendation&&<Badge className="border-0 bg-emerald-100 text-emerald-800">Recommended · Taluk match</Badge>}</div>{recommendation?<div className="rounded-lg border border-emerald-100 bg-white px-3 py-2"><p className="text-sm font-semibold text-slate-900">{recommendation.name||recommendation.warehouseName||"Local Hub"}</p><p className="mt-0.5 text-[11px] text-slate-600">{localHubAddressText(recommendation)}</p><p className="mt-1 text-[10px] font-medium text-emerald-700">Assigned by the customer's Taluk mapping. Distance and GPS are not used to select this hub.</p></div>:<div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900">{hubsQuery.isLoading?"Finding the Local Hub registered for this Taluk…":hubsQuery.isError?"Could not load Local Hubs. Refresh and try again.":"No active Local Hub is registered for this customer's Taluk in this district."}</div>}<select aria-label="Warehouse local hub" className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-xs" value={chosen} onChange={e=>setHubByOrder(v=>({...v,[selected.id]:e.target.value}))}><option value="">{candidates.length?"Choose another Local Hub for this Taluk":"No eligible Local Hub for this Taluk"}</option>{candidates.map((h:any)=><option key={String(h.id||h._id)} value={String(h.id||h._id)}>{h.name||h.warehouseName} · {h.district||"District unavailable"}</option>)}</select><div className="space-y-1"><label className="block text-xs font-semibold text-slate-800">Approved Local Hub Pickup Partner</label><select aria-label="Local Hub pickup partner" className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-xs" value={selectedPartner} onChange={e=>setPartnerByOrder(v=>({...v,[selected.id]:e.target.value}))}><option value="">{eligibleTeams.length?"Select partner with sufficient capacity":"No approved partner has sufficient capacity"}</option>{eligibleTeams.map((team:any)=><option key={team.id} value={team.id}>{team.name} · {team.vehicleNumber||team.vehicle} · {team.capacity} kg</option>)}</select></div>{selected.dispatchStatus==="Ready for Dispatch"&&<Button size="sm" className="h-10 w-full bg-emerald-700 font-semibold text-white hover:bg-emerald-800" disabled={!!busy||!chosen||!selectedPartner||!eligibleTeams.some((team:any)=>team.id===selectedPartner)} onClick={assignSelectedSameDistrictPartner}><Truck className="mr-2 h-4 w-4"/>Assign Pickup Partner<ArrowRight className="ml-2 h-4 w-4"/></Button>}{selected.dispatchStatus==="Partner Assigned"&&<div className="space-y-2"><p className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] text-blue-900">Partner assigned successfully. The order is available in Delivery Partner → Local Hub Transfers. The transfer remains pending until the partner clicks Start Transfer.</p><Button size="sm" className="h-10 w-full bg-emerald-700 font-semibold text-white hover:bg-emerald-800" disabled={!!busy} onClick={confirmSelectedSameDistrictDispatch}><Truck className="mr-2 h-4 w-4"/>Confirm &amp; Dispatch</Button></div>}{selected.dispatchStatus==="Dispatched / In Transit"&&<p className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] text-blue-900">Transfer started by the delivery partner. Track the transfer in the Local Hub Transfers section.</p>}</div>})()}
            {selectedDispatchOrders.length<=1&&selected.source==="warehouse"&&!selected.isB2BDeliveryGroup&&selected.route==="nearby"&&!isBulkEligible(selected)&&<Button size="sm" className="mt-2 bg-emerald-700 text-white" disabled={!!busy} onClick={()=>act(selected,"nearby")}>Verify packing &amp; dispatch to delivery</Button>}
            {selectedDispatchOrders.length<=1&&selected.source==="warehouse"&&selected.route==="inter_district"&&isSelectableForOperations(selected)&&<div className="mt-2 space-y-2 rounded-xl border border-violet-200 bg-violet-50/70 p-3"><div><p className="text-xs font-bold text-violet-950">Next process · Transfer to destination warehouse</p><p className="mt-1 text-[11px] leading-4 text-violet-800">Confirm the active warehouse serving the customer’s delivery district and assign a transfer partner. This route does not use a Local Hub.</p></div>{destinationWarehouseMatches(selected).length===1?<div className="rounded-lg border border-violet-100 bg-white px-3 py-2"><p className="text-[11px] font-semibold text-slate-800">Destination warehouse</p><p className="text-xs text-violet-900">{destinationWarehouseMatches(selected)[0].name} · {destinationWarehouseMatches(selected)[0].district}</p></div>:<p className="rounded-lg border border-amber-200 bg-amber-50 px-2 py-2 text-[11px] text-amber-900">{destinationWarehousesQuery.isLoading?"Checking active destination warehouse…":destinationWarehouseMatches(selected).length===0?"No active warehouse is configured for "+orderDestinationDistrict(selected)+". Add/activate the district warehouse before dispatch.":"Multiple active warehouses match this district. Resolve the duplicate warehouse configuration before dispatch."}</p>}<Button type="button" size="lg" className="h-11 w-full justify-center bg-emerald-700 text-sm font-bold text-white hover:bg-emerald-800" disabled={!!busy} onClick={event=>{event.preventDefault();event.stopPropagation();openTransferPartnerAssignment([selected]);}}><Truck className="mr-2 h-4 w-4"/>{busy?"Loading partner assignment…":"Assign destination warehouse & choose transfer partner"}<ArrowRight className="ml-2 h-4 w-4"/></Button></div>}
            {selected.source==="warehouse"&&selected.route==="inter_district"&&selected.dispatchStatus==="Dispatched / In Transit"&&<div className="mt-2 rounded-xl border border-blue-200 bg-blue-50 p-3"><p className="text-xs font-semibold text-blue-900">Transfer dispatched – awaiting destination receipt</p><p className="mt-1 text-[11px] leading-4 text-blue-800">Do not create another transfer. The destination warehouse must confirm the received quantity and condition before final delivery assignment.</p></div>}
            {selected.source==="warehouse"&&selected.route==="inter_district"&&selected.dispatchStatus==="Arrived at Destination"&&<div className="mt-2 rounded-xl border border-amber-200 bg-amber-50 p-3"><p className="text-xs font-semibold text-amber-950">Transfer already arrived – assignment is locked</p><p className="mt-1 text-[11px] leading-4 text-amber-900">Do not assign another transfer partner. Confirm the shipment’s physical receipt in Incoming Stock before continuing.</p><a href="/warehouse/incoming" className="mt-2 inline-flex text-xs font-semibold text-emerald-800 underline underline-offset-2">Open Incoming Stock</a></div>}
            {selectedDispatchOrders.length<=1&&!selected.isB2BDeliveryGroup&&isBulkEligible(selected)&&selected.route!=="inter_district"&&!(selected.source==="warehouse"&&selected.route==="same_district")&&!(selected.source==="farmer"&&selected.route==="same_district"&&["source","destination"].includes(norm(selected.currentWarehouseRole)))&&<Button size="lg" className="mt-2 h-11 w-full justify-center bg-emerald-700 text-sm font-bold text-white shadow-sm hover:bg-emerald-800" disabled={!!busy||(selected.route==="nearby"&&selected.source==="farmer"&&Boolean(selected.nearbyDeliveryPublished||selected.deliveryPartnerId))||(selected.route==="same_district"&&selected.source==="warehouse"&&!getSelectedHubId(selected))} onClick={()=>{if(selected.source==="farmer"&&selected.route==="inter_district"&&destinationLegStatus(selected)==="received_at_destination"){act(selected,"hub-handoff");}else if(selected.source==="farmer"&&selected.route==="inter_district"){openTransferPartnerAssignment([selected]);}else act(selected,selected.route==="nearby"?"nearby":selected.route==="same_district"?(selected.source==="farmer"&&selected.currentWarehouseRole==="destination"?"hub-handoff":"same"):"destination");}}><Truck className="mr-2 h-5 w-5"/>{busy?"Publishing order…":selected.route==="nearby"?(selected.source==="farmer"?"Publish to Delivery Partners":"Publish delivery request"):selected.route==="same_district"?(selected.source==="farmer"?(selected.currentWarehouseRole==="destination"?"Continue same-district route to local hub":"Create local-hub transfer"):"Dispatch to local hub"):selected.source==="warehouse"?"Assign destination & transfer team, then dispatch":(destinationLegStatus(selected)==="received_at_destination"&&selected.currentWarehouseRole==="destination"?"Continue to local hub":"Prepare transfer & assign pickup team")}<ArrowRight className="ml-2 h-4 w-4"/></Button>}
            {selected.route==="route_review"&&(()=>{const reason=firstText(selected.routeReviewReason,selected.routeReviewDetails,selected.routeDecisionReason,selected.routeIssue,selected.routeError,selected.locationIssue,selected.locationValidationMessage,selected.validationMessage,selected.reviewReason,selected.exceptionReason,selected.routingError)||(!getDeliveryAddress(selected)?"Customer delivery address is missing.":!orderDestinationDistrict(selected)?"Delivery district is missing or could not be identified.":"The delivery route needs review before dispatch.");const addressValue=routeCorrection[selected.id]?.address??(typeof (selected.deliveryAddress||selected.shippingAddress)==="string"?(selected.deliveryAddress||selected.shippingAddress):firstText(selected.deliveryAddress?.addressLine1,selected.deliveryAddress?.address_line1,selected.deliveryAddress?.street,selected.deliveryAddress?.line1,selected.shippingAddress?.addressLine1)||"");const localityValue=routeCorrection[selected.id]?.locality??String(firstText(selected.deliveryAddress?.locality,selected.deliveryAddress?.area,selected.deliveryAddress?.village,selected.deliveryAddress?.city,selected.deliveryAddress?.town,selected.deliveryLocality,selected.deliveryCity)||"");const districtValue=routeCorrection[selected.id]?.district??String(firstText(selected.deliveryAddress?.district,selected.deliveryAddress?.districtName,selected.deliveryDistrict,selected.destinationDistrict,selected.customerDistrict)||"");const stateValue=routeCorrection[selected.id]?.state??String(firstText(selected.deliveryAddress?.state,selected.shippingAddress?.state)||"");const pincodeValue=routeCorrection[selected.id]?.pincode??String(firstText(selected.deliveryAddress?.zipCode,selected.deliveryAddress?.zip_code,selected.deliveryAddress?.postalCode,selected.deliveryAddress?.pincode)||"");return <div className="space-y-3">
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3">
              <div className="flex items-center justify-between gap-1">
                {["Assign Partner","Plan Route","Dispatch","Deliver"].map((label,index)=><div key={label} className="flex min-w-0 flex-1 flex-col items-center text-center"><span className={"flex h-8 w-8 items-center justify-center rounded-full border-2 text-xs font-bold "+(index===0?"border-emerald-700 bg-emerald-700 text-white":"border-slate-300 bg-white text-slate-400")}>{index+1}</span><span className="mt-1 text-[9px] font-semibold text-slate-600">{label}</span></div>)}
              </div>
            </div>
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-3">
              <div className="flex items-start gap-3"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-100 text-emerald-700"><Truck className="h-5 w-5"/></span><div><h3 className="text-sm font-bold text-slate-900">Route Review &amp; Correction</h3><p className="mt-0.5 text-xs leading-5 text-slate-600">Review and correct the delivery details to make this order ready for dispatch.</p></div></div>
            </div>
            <div className="flex items-start gap-3 rounded-xl border border-amber-300 bg-amber-50 p-3"><span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-amber-100 text-amber-700"><AlertTriangle className="h-4 w-4"/></span><div><p className="text-sm font-bold text-amber-950">Route review required</p><p className="mt-0.5 text-xs leading-5 text-amber-900">Dispatch is blocked until the delivery details are updated.</p><div className="mt-2 rounded-lg border border-amber-200 bg-white px-3 py-2"><p className="text-[9px] font-bold uppercase tracking-wide text-amber-800">Problem detected</p><p className="mt-1 text-xs leading-5 text-slate-800">{String(reason)}</p></div></div></div>
            <section className="overflow-hidden rounded-xl border border-emerald-200 bg-white">
              <div className="border-b border-emerald-100 bg-emerald-50 px-4 py-3"><h3 className="text-sm font-bold text-emerald-950">Update Delivery Details</h3><p className="mt-0.5 text-[11px] text-emerald-800">Enter the customer's correct delivery address and district.</p></div>
              <div className="space-y-3 p-4">
                <label className="block text-xs font-semibold text-slate-800">Customer Delivery Address <span className="text-red-600">*</span><Input value={addressValue} onChange={e=>setRouteCorrection(v=>({...v,[selected.id]:{...v[selected.id],address:e.target.value}}))} placeholder="House no., street, area, village" className="mt-1.5 h-10 text-sm"/></label>
                <div className="grid grid-cols-2 gap-2"><label className="block text-xs font-semibold text-slate-800">Delivery Locality / City <span className="text-red-600">*</span><Input value={localityValue} onChange={e=>setRouteCorrection(v=>({...v,[selected.id]:{...v[selected.id],locality:e.target.value}}))} placeholder="e.g., Lalgudi" className="mt-1.5 h-10 text-sm"/></label><label className="block text-xs font-semibold text-slate-800">Delivery District <span className="text-red-600">*</span><Input value={districtValue} onChange={e=>setRouteCorrection(v=>({...v,[selected.id]:{...v[selected.id],district:e.target.value}}))} placeholder="e.g., Tiruchirappalli" className="mt-1.5 h-10 text-sm"/></label><label className="block text-xs font-semibold text-slate-800">State <span className="text-red-600">*</span><Input value={stateValue} onChange={e=>setRouteCorrection(v=>({...v,[selected.id]:{...v[selected.id],state:e.target.value}}))} placeholder="e.g., Tamil Nadu" className="mt-1.5 h-10 text-sm"/></label><label className="block text-xs font-semibold text-slate-800">PIN Code <span className="text-red-600">*</span><Input value={pincodeValue} maxLength={6} onChange={e=>setRouteCorrection(v=>({...v,[selected.id]:{...v[selected.id],pincode:e.target.value.replace(/\D/g,"").slice(0,6)}}))} placeholder="6-digit PIN code" className="mt-1.5 h-10 text-sm"/></label></div>
                <div className="flex items-start gap-2 rounded-xl border border-blue-200 bg-blue-50 px-3 py-3"><MapPin className="mt-0.5 h-4 w-4 shrink-0 text-blue-600"/><div><p className="text-xs font-bold text-blue-950">Source Warehouse District</p><p className="mt-0.5 text-[11px] leading-4 text-blue-800">Automatically taken from your warehouse address and settings. You do not need to enter it here.</p></div></div>
                <Button size="lg" className="h-11 w-full bg-emerald-700 text-sm font-bold text-white hover:bg-emerald-800" disabled={!!busy||!selected.orderId||addressValue.trim().length<5||!localityValue.trim()||!districtValue.trim()||!stateValue.trim()||!/^\d{6}$/.test(pincodeValue.trim())} onClick={async()=>{let saved=false;try{setWorking(selected.id+"route-correction");if(selected.source==="farmer"){const latest=await api.get("/warehouse/me/farmer-fulfillment-transfers");const transfers=latest?.data?.transfers||latest?.transfers||[];const assigned=transfers.some((order:any)=>String(order.orderId||order.id||order._id||"")===String(selected.orderId));if(!assigned){await Promise.all([farmerQuery.refetch({throwOnError:true}),outgoingQuery.refetch({throwOnError:true})]);setSelectedKey("");toast.error("This order is not currently assigned to your warehouse, so route details cannot be changed here. The refreshed queue shows only currently assigned orders.");return;}}const response=await api.put("/warehouse/me/orders/"+encodeURIComponent(selected.orderId)+"/route-correction",{deliveryAddress:addressValue,deliveryLocality:localityValue,deliveryDistrict:districtValue,deliveryState:stateValue,deliveryPincode:pincodeValue});saved=true;await Promise.all([farmerQuery.refetch({throwOnError:true}),outgoingQuery.refetch({throwOnError:true})]);setRouteCorrection(v=>{const next={...v};delete next[selected.id];return next;});setSelectedKey("");const route=norm(response?.data?.routeCategory||response?.data?.farmerFulfillmentRouteType);const routeSection=ROUTES.find(item=>item.key===route);if(routeSection)setActiveRoute(routeSection.key);toast.success(response?.message||"Delivery details saved successfully. Customer delivery details have been updated and the route has been recalculated. The order is now ready for route processing.");}catch(e:any){toast.error(saved?"Delivery details were saved, but the updated route could not be refreshed. Refresh the page to see the latest route.":e?.message||"Unable to save delivery details");}finally{setWorking("");}}}>{busy===selected.id+"route-correction"?"Saving & rechecking…":"Save Delivery Details & Recheck Route"} <RefreshCw className="ml-1 h-4 w-4"/></Button>
                <p className="text-[10px] leading-4 text-slate-500">The order remains blocked from dispatch until the saved details pass route validation.</p>
              </div>
            </section>
          </div>;})()}
          </div>
          </div>
        </div>}
        {!selectedKey&&selectedDispatchOrders.length===0&&<div className="flex min-h-[590px] flex-col justify-center gap-8 px-1 py-7">
          <div className="mx-auto w-full max-w-sm text-center">
            <div className="relative mx-auto mb-5 flex h-40 w-40 items-center justify-center rounded-full bg-emerald-50">
              <div className="relative flex h-28 w-24 flex-col items-center justify-center gap-2 rounded-2xl border-[3px] border-emerald-700 bg-white px-3 shadow-sm">
                <div className="absolute -top-2.5 h-4 w-12 rounded-md border-2 border-emerald-700 bg-emerald-100"/>
                <div className="flex w-full items-center gap-1.5"><CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600"/><span className="h-1.5 flex-1 rounded-full bg-emerald-200"/></div>
                <div className="flex w-full items-center gap-1.5"><CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600"/><span className="h-1.5 flex-1 rounded-full bg-emerald-200"/></div>
                <div className="flex w-full items-center gap-1.5"><span className="h-4 w-4 shrink-0 rounded-full border-2 border-emerald-200"/><span className="h-1.5 flex-1 rounded-full bg-slate-100"/></div>
              </div>
              <div className="absolute bottom-7 right-5 flex h-12 w-12 items-center justify-center rounded-full border-4 border-emerald-50 bg-emerald-600 text-white shadow-md"><ArrowRight className="h-6 w-6"/></div>
            </div>
            <h3 className="text-2xl font-bold tracking-tight text-slate-900">No Orders Selected</h3>
            <p className="mx-auto mt-3 max-w-xs text-sm leading-6 text-slate-600">Select one or more orders from the list to view available operations and process dispatch.</p>
          </div>
          <section className="mx-auto w-full max-w-lg overflow-hidden rounded-xl border border-emerald-200 bg-white">
            <div className="flex items-center gap-2 border-b border-emerald-100 bg-emerald-50 px-4 py-3.5"><CheckCircle2 className="h-5 w-5 text-emerald-700"/><h3 className="text-sm font-bold text-emerald-900">Available Operations (after selection)</h3></div>
            <div className="space-y-3.5 px-4 py-4">
              {["Assign delivery partner","Plan and confirm route","Dispatch selected orders","Transfer to destination warehouse (if required)"].map((item)=><div key={item} className="flex items-center gap-3 text-sm text-slate-700"><span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><CheckCircle2 className="h-4 w-4"/></span><span>{item}</span></div>)}
            </div>
          </section>
        </div>}
      </CardContent></Card>
    </div>
    <p className="text-xs text-muted-foreground">All transfer receipt, route reclassification, partner assignment and dispatch actions are managed in this Fulfillment &amp; Dispatch workspace. No separate Farmer Fulfillment or Outgoing / Dispatch page is required to continue a received transfer.</p>
  </div>;
}
