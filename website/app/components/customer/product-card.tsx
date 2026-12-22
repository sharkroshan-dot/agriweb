"use client";

import Image from "next/image";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, CheckCircle2, Heart, MapPin, Package, ShoppingCart, Star, XCircle } from "lucide-react";
import { Button } from "../ui/button";
import { Card, CardContent, CardFooter, CardHeader } from "../ui/card";
import { cn, formatPrice } from "../../lib/utils";
import { useCartStore } from "../../lib/store/cart-store";
import { useWishlist } from "../../lib/hooks/use-wishlist";
import toast from "react-hot-toast";

interface ProductCardProps {
	product: any;
	compact?: boolean;
	list?: boolean;
}

export function ProductCard({ product, compact = false, list = false }: ProductCardProps) {
	const router = useRouter();
	const addItem = useCartStore((s: any) => s.addItem);
	const { isWishlisted, toggle } = useWishlist();
	const productId = product.id || product._id;
	const wishlisted = isWishlisted(productId);
	const image = product.images?.[0] || product.image || "/images/placeholder-product.jpg";
	const stockValue = product.availableQuantity ?? product.availableStock ?? null;
	const hasStockValue = (product.stockAvailabilityKnown === true || stockValue !== null && stockValue !== undefined) &&
		stockValue !== null && stockValue !== undefined && Number.isFinite(Number(stockValue));
	const availableQuantity = hasStockValue ? Math.max(0, Number(stockValue)) : 0;
	const formattedQuantity = Number.isInteger(availableQuantity) ? String(availableQuantity) : availableQuantity.toFixed(2).replace(/\\.?0+$/, "");
	const stockUnit = product.stockUnit || product.unit || "unit";
	const isAvailable = hasStockValue && availableQuantity > 0;
	const isLowStock = isAvailable && availableQuantity <= 5;
	const stockLabel = !hasStockValue ? "Checking availability" :
		!isAvailable ? "Out of Stock" :
		isLowStock ? "Low Stock" : "In Stock";
	const stockDescription = !hasStockValue ? "Live quantity is being checked" :
		!isAvailable ? `0 ${stockUnit} available` :
		isLowStock ? `Only ${formattedQuantity} ${stockUnit} left` :
		`${formattedQuantity} ${stockUnit} available`;
	const StockStatusIcon = !hasStockValue ? Package : !isAvailable ? XCircle : isLowStock ? AlertTriangle : CheckCircle2;
	const stockStatusClass = !hasStockValue
		? "border-slate-200 bg-slate-100 text-slate-700"
		: !isAvailable
			? "border-rose-200 bg-rose-600 text-white"
			: isLowStock
				? "border-amber-200 bg-amber-400 text-amber-950"
				: "border-emerald-200 bg-emerald-600 text-white";
	const stockQuantityClass = !hasStockValue
		? "border-slate-200 bg-slate-50 text-slate-700"
		: !isAvailable
			? "border-rose-200 bg-rose-50 text-rose-800"
			: isLowStock
				? "border-amber-200 bg-amber-50 text-amber-900"
				: "border-emerald-200 bg-emerald-50 text-emerald-900";

	const handleAddToCart = (e: React.MouseEvent) => {
		e.preventDefault();
		e.stopPropagation();
		if (!hasStockValue || availableQuantity < 1) {
			toast.error("Live stock is unavailable. Open the product page to retry the stock check.");
			return;
		}
		addItem({
			id: productId,
			name: product.name,
			price: product.price,
			quantity: 1,
			image,
			farmerName: product.farmerName,
			unit: product.unit,
			pickupAvailable: product.pickupAvailable ?? false,
			farmAddress: product.farmAddress || "",
		});
		toast.success(`${product.name} added to cart!`);
	};

	const handleStockAction = (e: React.MouseEvent) => {
		e.preventDefault();
		e.stopPropagation();
		if (!hasStockValue) return;
		if (!isAvailable) {
			// Open product details where the customer can subscribe to the
			// existing back-in-stock notification.
			router.push(`/product/${productId}`);
			return;
		}
		handleAddToCart(e);
	};

	const handleWishlist = (e: React.MouseEvent) => {
		e.preventDefault();
		e.stopPropagation();
		toggle(productId);
	};

	const vStatus = product.verificationStatus;
	const verified = vStatus === "verified" || vStatus === "buyer_verified";
	if (list) {
		return (
			<div className="group flex min-w-0 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition hover:border-emerald-200 hover:shadow-md sm:flex-row">
				<Link href={`/product/${productId}`} className="relative block aspect-[4/3] w-full shrink-0 overflow-hidden bg-slate-100 sm:aspect-square sm:w-40 md:w-44">
					<Image src={image} alt={product.name || "Fresh produce"} fill sizes="(max-width: 640px) 100vw, 176px" className="object-cover transition-transform duration-300 group-hover:scale-105" />
					<span className={cn("absolute right-2 top-2 inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[10px] font-extrabold shadow-sm",stockStatusClass)}>
						<StockStatusIcon className="h-3.5 w-3.5" />{stockLabel}
					</span>
				</Link>
				<div className="flex min-w-0 flex-1 flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
					<div className="min-w-0">
						<div className="mb-1 flex flex-wrap items-center gap-2">
							<span className="rounded-full bg-emerald-50 px-2 py-1 text-[10px] font-semibold text-emerald-700">Farm fresh</span>
							{verified && <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-emerald-700"><CheckCircle2 className="h-3 w-3"/>Verified farmer</span>}
						</div>
						<Link href={`/product/${productId}`}><h3 className="truncate text-base font-semibold text-slate-900 group-hover:text-emerald-700">{product.name}</h3></Link>
						<p className="mt-1 truncate text-sm text-slate-500">{product.farmerName || "Local Farmer"}</p>
						<div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-500">
							<span className="inline-flex items-center gap-1"><Star className="h-3 w-3 text-yellow-500"/>{product.rating || 4.5}</span>
						</div>
						<div className={cn("mt-3 flex items-center gap-2 rounded-xl border px-3 py-2.5 text-xs",stockQuantityClass)}>
							<Package className="h-4 w-4 shrink-0" />
							<span className="font-semibold">Available quantity</span>
							<span className="ml-auto text-right font-extrabold">{stockDescription}</span>
						</div>
					</div>
					<div className="flex shrink-0 items-center justify-between gap-4 sm:flex-col sm:items-end">
						<div className="text-right"><p className="text-lg font-bold text-emerald-700">{formatPrice(product.price) ?? "N/A"}</p><p className="text-xs text-slate-500">per {product.unit || "kg"}</p></div>
						<Button size="sm" className="rounded-full bg-emerald-700 hover:bg-emerald-800" onClick={handleStockAction} disabled={!hasStockValue}>
							<ShoppingCart className="mr-1.5 h-4 w-4"/>{!hasStockValue?"Checking…":isAvailable?"Add to Cart":"Notify Me"}
						</Button>
					</div>
				</div>
			</div>
		);
	}

	if (compact) {
		return (
			<Link href={`/product/${productId}`} className="group">
				<div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition-all hover:-translate-y-0.5 hover:border-emerald-200 hover:shadow-md">
					<div className="relative aspect-square overflow-hidden bg-slate-100">
						<Image
							src={image}
							alt={product.name}
							fill
							className="object-cover transition-transform group-hover:scale-105"
						/>
						<span className={cn("absolute right-2 top-2 inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[10px] font-extrabold shadow-sm",stockStatusClass)}>
							<StockStatusIcon className="h-3.5 w-3.5" />{stockLabel}
						</span>
					</div>
					<div className="p-3">
						<div className="mb-2 flex items-start justify-between gap-2">
							<span className="rounded-full bg-emerald-50 px-2 py-1 text-[10px] font-semibold text-emerald-700">Farm fresh</span>
							<span className="text-xs text-slate-500">{product.unit || "kg"}</span>
						</div>
						<h3 className="line-clamp-1 text-sm font-semibold text-slate-900">{product.name}</h3>
						<div className="mt-2">
							<span className="font-bold text-slate-900">{formatPrice(product.price) ?? "N/A"}</span>
							<span className="ml-1 text-xs text-slate-500">/ {product.unit || "kg"}</span>
						</div>
						<div className="mt-1 flex items-center gap-1 text-xs text-slate-500">
							<Star className="h-3 w-3 fill-yellow-400 text-yellow-500" />
							<span>{product.rating || 4.5}</span>
						</div>
						<div className={cn("mt-3 flex min-h-11 items-center gap-2 rounded-xl border px-3 py-2.5 text-xs",stockQuantityClass)}>
							<Package className="h-4 w-4 shrink-0" />
							<span className="font-semibold">Available quantity</span>
							<span className="ml-auto text-right font-extrabold">{stockDescription}</span>
						</div>
						<Button
							size="sm"
							variant="outline"
							className="mt-3 h-10 w-full rounded-lg border-emerald-600 bg-white font-semibold text-emerald-700 shadow-none hover:bg-emerald-50 hover:text-emerald-800 disabled:cursor-not-allowed disabled:border-slate-200 disabled:bg-slate-100 disabled:text-slate-400"
							onClick={handleStockAction}
							disabled={!hasStockValue}
							aria-label={!hasStockValue ? `Checking stock for ${product.name}` : isAvailable ? `Add ${product.name} to cart` : `Notify me when ${product.name} is available`}
						>
							<ShoppingCart className="mr-2 h-4 w-4" />
							{!hasStockValue ? "Checking availability" : isAvailable ? "Add to Cart" : "Notify Me"}
						</Button>
					</div>
				</div>
			</Link>
		);
	}

	return (
	<Link href={`/product/${productId}`} className="group block h-full">
		<Card className="flex h-full flex-col overflow-hidden border-slate-200 transition-all hover:-translate-y-0.5 hover:border-emerald-300 hover:shadow-lg">
				<CardHeader className="p-0">
					<div className="relative aspect-square overflow-hidden bg-slate-100">
						<Image
							src={image}
							alt={product.name}
							fill
							className="object-cover transition-transform duration-300 group-hover:scale-110"
						/>
						{(product.isOrganic || verified) && (
							<span className="absolute left-3 top-3 inline-flex items-center gap-1 rounded-full bg-white/95 px-2 py-1 text-[10px] font-semibold text-emerald-800 shadow-sm">
								<CheckCircle2 className="h-3 w-3" /> {product.isOrganic ? "Organic" : "Verified"}
							</span>
						)}
						<span className={cn("absolute right-3 bottom-3 inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[10px] font-extrabold shadow-sm",stockStatusClass)}>
							<StockStatusIcon className="h-3.5 w-3.5" />{stockLabel}
						</span>
						<Button
							variant="ghost"
							className={cn(
								"absolute right-3 top-3 rounded-full bg-white/80 backdrop-blur-sm",
								wishlisted && "text-red-500"
							)}
							onClick={handleWishlist}
						>
							<Heart className={cn("h-4 w-4", wishlisted && "fill-current")} />
						</Button>
					</div>
				</CardHeader>
				<CardContent className="p-4">
					<div className="flex items-start justify-between gap-2">
						<div className="flex-1 min-w-0">
							<h3 className="line-clamp-1 text-sm font-medium group-hover:text-emerald-600">{product.name}</h3>
							<p className="truncate text-xs text-slate-500">{product.farmerName || "Local Farmer"}</p>
						</div>
						<div className="flex items-center gap-1 text-sm">
							<Star className="h-3 w-3 text-yellow-500" />
							<span>{product.rating || 4.5}</span>
						</div>
					</div>
					<div className="mt-3 flex items-end justify-between gap-2">
						<div>
							<span className="text-lg font-bold text-slate-900">{formatPrice(product.price) ?? "N/A"}</span>
							<span className="ml-1 text-xs text-gray-500">/{product.unit || stockUnit}</span>
						</div>
					</div>
					<div className={cn("mt-3 flex min-h-11 items-center gap-2 rounded-xl border px-3 py-2.5 text-xs",stockQuantityClass)}>
						<Package className="h-4 w-4 shrink-0" />
						<span className="font-semibold">Available quantity</span>
						<span className="ml-auto text-right font-extrabold">{stockDescription}</span>
					</div>
				</CardContent>
			<CardFooter className="mt-auto p-4 pt-0">
				<div className="w-full space-y-2">
					{product.farmDistanceKm && <p className="flex items-center gap-1 text-xs text-slate-500"><MapPin className="h-3.5 w-3.5 text-emerald-600" />{Number(product.farmDistanceKm).toFixed(1)} km away</p>}
				<Button className="w-full" onClick={handleStockAction} disabled={!hasStockValue}>
					<ShoppingCart className="mr-2 h-4 w-4" />
					{!hasStockValue?"Checking availability":isAvailable?"Add to Cart":"Notify Me"}
				</Button>
				</div>
				</CardFooter>
			</Card>
		</Link>
	);
}

