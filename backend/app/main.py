# backend/app/main.py
from fastapi import FastAPI, HTTPException, status
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, RedirectResponse
from contextlib import asynccontextmanager
from datetime import datetime
import logging
import os
from bson import ObjectId
import fastapi.encoders as _fastapi_encoders

from app.core.config import settings
from app.core.upload_storage import get_upload_directory
from app.core.logging import setup_logging
from app.core.exceptions import setup_exception_handlers
from app.middleware.disconnect import DisconnectSafeASGIMiddleware
from app.database.mongodb import MongoDB
from app.database.redis import RedisClient
from app.services.inventory_service import inventory_service

# Monkey-patch FastAPI's jsonable_encoder to handle BSON ObjectId globally
import fastapi.routing as _fastapi_routing
_original_jsonable_encoder = _fastapi_encoders.jsonable_encoder

def _jsonable_encoder_with_objectid(obj, *args, **kwargs):
    if isinstance(obj, ObjectId):
        return str(obj)
    return _original_jsonable_encoder(obj, *args, **kwargs)

# Replace in all modules that imported it (they hold local references)
_fastapi_encoders.jsonable_encoder = _jsonable_encoder_with_objectid
_fastapi_routing.jsonable_encoder = _jsonable_encoder_with_objectid

# Setup logging
logger = setup_logging()

DEFAULT_CATEGORIES = [
    {"name": "Vegetables", "slug": "vegetables", "description": "Fresh vegetables", "icon": "🥬", "isActive": True},
    {"name": "Fruits", "slug": "fruits", "description": "Fresh fruits", "icon": "🍎", "isActive": True},
    {"name": "Dairy", "slug": "dairy", "description": "Milk, cheese, yogurt", "icon": "🥛", "isActive": True},
    {"name": "Grains", "slug": "grains", "description": "Rice, wheat, cereals", "icon": "🌾", "isActive": True},
    {"name": "Spices", "slug": "spices", "description": "Spices and seasonings", "icon": "🌶️", "isActive": True},
    {"name": "Herbs", "slug": "herbs", "description": "Fresh herbs", "icon": "🌿", "isActive": True},
    {"name": "Poultry", "slug": "poultry", "description": "Chicken, eggs", "icon": "🐔", "isActive": True},
    {"name": "Meat", "slug": "meat", "description": "Fresh meat", "icon": "🥩", "isActive": True},
    {"name": "Seafood", "slug": "seafood", "description": "Fish and seafood", "icon": "🐟", "isActive": True},
    {"name": "Nuts & Seeds", "slug": "nuts-seeds", "description": "Dry fruits and seeds", "icon": "🥜", "isActive": True},
    {"name": "Beverages", "slug": "beverages", "description": "Juices and drinks", "icon": "🧃", "isActive": True},
    {"name": "Organic", "slug": "organic", "description": "Certified organic produce", "icon": "🌱", "isActive": True},
]

async def seed_categories():
    try:
        from app.database.mongodb import MongoDB
        import datetime
        collection = MongoDB.get_collection("categories")
        count = await collection.count_documents({})
        if count == 0:
            now = datetime.datetime.utcnow()
            for cat in DEFAULT_CATEGORIES:
                cat["createdAt"] = now
                cat["updatedAt"] = now
            await collection.insert_many(DEFAULT_CATEGORIES)
            logger.info(f"✅ Seeded {len(DEFAULT_CATEGORIES)} default categories")
        else:
            logger.info(f"ℹ️  Categories collection already has {count} entries")
    except Exception as exc:
        logger.warning(f"⚠️ Category seeding warning: {exc}")

import asyncio

async def reservation_expiry_loop():
    """Periodically expire stale reservations every 60 seconds."""
    while True:
        try:
            await inventory_service.expire_reservations()
        except Exception as e:
            logger.warning(f"Reservation expiry error: {e}")
        await asyncio.sleep(60)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("🚀 Starting AgriConnect AI Backend...")
    expiry_task = None
    workflow_task = None
    recurring_supply_task = None
    basket_task = None
    chat_archive_task = None
    try:
        await MongoDB.connect()
        await RedisClient.connect()
        await seed_categories()
        from app.api.v1.master_crops import seed_master_crops
        await seed_master_crops()
        from app.repositories.audit_log_repository import audit_log_repository
        await audit_log_repository.ensure_ttl_index()
        expiry_task = asyncio.create_task(reservation_expiry_loop())
        from app.api.v1 import subscriptions as _subscriptions
        basket_task = asyncio.create_task(_subscriptions.basket_scheduler_loop())
        from app.services.fulfillment_workflow_orchestrator import FulfillmentWorkflowOrchestrator
        await FulfillmentWorkflowOrchestrator.ensure_indexes()
        async def workflow_reconciliation_loop():
            while True:
                try:
                    await FulfillmentWorkflowOrchestrator.reconcile_active_orders(limit=500)
                except Exception:
                    logger.exception("Cross-role fulfillment reconciliation failed")
                await asyncio.sleep(15)
        workflow_task = asyncio.create_task(workflow_reconciliation_loop())
        async def recurring_supply_scheduler_loop():
            # Run once at startup, then hourly. Generation is idempotency-guarded per contract schedule date.
            while True:
                try:
                    from app.api.v1.b2b import generate_due_supply_orders
                    result = await generate_due_supply_orders({"role": "admin"})
                    count = int((result.get("data") or {}).get("count") or 0)
                    if count:
                        logger.info("Recurring supply scheduler generated %s B2B order(s)", count)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Recurring supply order generation failed")
                await asyncio.sleep(3600)
        recurring_supply_task = asyncio.create_task(recurring_supply_scheduler_loop())

        async def completed_chat_archive_loop():
            # Run once at startup, then hourly. The database update is
            # idempotent, so multiple API workers cannot duplicate audit events.
            while True:
                try:
                    from app.api.v1.chat import archive_expired_completed_conversations
                    result = await archive_expired_completed_conversations()
                    if result.get("archived"):
                        logger.info(
                            "Chat retention sweep archived %s conversation(s) after checking %s",
                            result["archived"],
                            result.get("checked", 0),
                        )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Completed chat retention sweep failed")
                await asyncio.sleep(3600)

        chat_archive_task = asyncio.create_task(completed_chat_archive_loop())
        logger.info("✅ Database connections established")
    except Exception as exc:
        logger.error(f"❌ Database startup failed: {exc}")
        if not settings.DEBUG:
            raise
    yield
    # Shutdown
    logger.info("🛑 Shutting down...")
    if expiry_task:
        expiry_task.cancel()
    if workflow_task:
        workflow_task.cancel()
    if recurring_supply_task:
        recurring_supply_task.cancel()
    if basket_task:
        basket_task.cancel()
    if chat_archive_task:
        chat_archive_task.cancel()
    try:
        await MongoDB.close()
        await RedisClient.close()
    except Exception as exc:
        logger.warning(f"⚠️ Shutdown warning: {exc}")
    logger.info("✅ Database connections closed")

# Create app
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Smart Agriculture Marketplace API",
        docs_url=None,
    redoc_url="/api/redoc",
    lifespan=lifespan
)

OPENAPI_URL = app.openapi_url


@app.get("/api/docs", include_in_schema=False)
async def swagger_ui_with_api_count():
        docs = get_swagger_ui_html(
                openapi_url=OPENAPI_URL,
                title=f"{settings.PROJECT_NAME} - Swagger UI",
                oauth2_redirect_url="/docs/oauth2-redirect",
        )
        html = docs.body.decode("utf-8")
        html = html.replace(
                '<div id="swagger-ui">',
                '<div id="api-inventory" role="status" '
                'style="padding: 10px 20px; font: 600 14px sans-serif; color: #3b4151;">'
                'Loading API inventory...</div>\n<div id="swagger-ui">',
        )
        html = html.replace(
                "</body>",
                """<script>
                fetch('/openapi.json')
                    .then(response => response.json())
                    .then(spec => {
                        const methods = new Set(['get', 'post', 'put', 'patch', 'delete', 'options', 'head', 'trace']);
                        let paths = 0;
                        let operations = 0;
                        for (const item of Object.values(spec.paths || {})) {
                            const count = Object.keys(item).filter(method => methods.has(method.toLowerCase())).length;
                            if (count) paths += 1;
                            operations += count;
                        }
                        document.getElementById('api-inventory').textContent =
                            `API inventory: ${paths} paths / ${operations} operations`;
                    })
                    .catch(() => {
                        document.getElementById('api-inventory').textContent = 'API inventory unavailable';
                    });
                </script></body>""",
        )
        return HTMLResponse(content=html)


@app.get("/docs/oauth2-redirect", include_in_schema=False)
async def swagger_ui_oauth2_redirect():
        return get_swagger_ui_oauth2_redirect_html()

# Serve uploaded files
UPLOAD_DIRECTORY = get_upload_directory()
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIRECTORY), check_dir=True), name="uploads")

# Rate limiting (per-IP, stricter on auth endpoints).
# Register before CORS so CORS remains the outermost middleware and browser
# clients receive CORS headers for preflight and error responses.
from app.middleware.rate_limit import RateLimitMiddleware
app.add_middleware(RateLimitMiddleware)

# Security headers (CSP, HSTS, X-Frame-Options, etc.)
from app.middleware.security_headers import SecurityHeadersMiddleware
app.add_middleware(SecurityHeadersMiddleware)

# CORS must be the outermost user middleware so its headers are also attached
# to error responses from downstream middleware/endpoints. Explicitly allow the
# local Next.js dev origins even when BACKEND_CORS_ORIGINS is unset in .env.
configured_origins = list(settings.BACKEND_CORS_ORIGINS or [])
local_dev_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
cors_origins = list(dict.fromkeys([*configured_origins, *local_dev_origins]))
cors_regex = settings.BACKEND_CORS_ORIGIN_REGEX
if settings.DEBUG and not cors_regex:
    cors_regex = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
# CORS is applied as an outer ASGI wrapper at the end of this module.
# This ensures CORS headers are added even when Starlette's server-error
# middleware turns an unhandled exception into a 500 response.

# Exception handlers
setup_exception_handlers(app)

@app.get("/")
async def root():
    return {
        "message": f"Welcome to {settings.PROJECT_NAME} API",
        "version": settings.VERSION,
        "status": "operational",
        "docs": "/api/docs"
    }


@app.get("/docs", include_in_schema=False)
async def legacy_docs():
    return RedirectResponse(url="/api/docs", status_code=307)

@app.get("/redoc", include_in_schema=False)
async def legacy_redoc():
    return RedirectResponse(url="/api/redoc", status_code=307)

@app.get("/health/live")
async def liveness_check():
    return {"status": "alive", "timestamp": datetime.utcnow().isoformat()}

@app.get("/health/ready")
async def readiness_check():
    database = await MongoDB.health_check()
    redis = await RedisClient.health_check()
    if not database or not redis:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"database": database, "redis": redis},
        )
    return {"status": "ready", "services": {"database": True, "redis": True}, "timestamp": datetime.utcnow().isoformat()}

@app.get("/health")
async def health_check():
    database = await MongoDB.health_check()
    redis = await RedisClient.health_check()
    return {
        "status": "healthy" if database and redis else "degraded",
        "services": {"database": database, "redis": redis},
        "timestamp": datetime.utcnow().isoformat(),
    }

# Import and include routers
from app.api.v1 import auth, users, products, orders, payments, farmers, warehouse, delivery, notifications, analytics, community_delivery, customers, marketplace, logistics, community_buying, farmer_offers, cooperatives, settlements
from app.api.v1 import admin, coupons, complaints, kyc, settings as settings_router, delivery_ratings
from app.api.v1 import quality, workflow
from app.api.v1 import education
from app.api.v1 import ai
_ai_router = ai.router

app.include_router(auth.router, prefix="/api/v1/auth", tags=["Authentication"])
app.include_router(users.router, prefix="/api/v1/users", tags=["Users"])
app.include_router(products.router, prefix="/api/v1/products", tags=["Products"])
app.include_router(farmer_offers.router, prefix="/api/v1/farmer-offers", tags=["Farmer Offers & Coupons"])
app.include_router(cooperatives.router, prefix="/api/v1/cooperatives", tags=["Farmer Cooperatives"])
app.include_router(orders.router, prefix="/api/v1/orders", tags=["Orders"])
app.include_router(payments.router, prefix="/api/v1/payments", tags=["Payments"])
app.include_router(farmers.router, prefix="/api/v1/farmers", tags=["Farmers"])
app.include_router(warehouse.router, prefix="/api/v1/warehouse", tags=["Warehouse"])
app.include_router(delivery.router, prefix="/api/v1/delivery", tags=["Delivery"])
app.include_router(notifications.router, prefix="/api/v1/notifications", tags=["Notifications"])
app.include_router(analytics.router, prefix="/api/v1/analytics", tags=["Analytics"])
app.include_router(community_delivery.router, prefix="/api/v1/community-delivery", tags=["Community Delivery"])
app.include_router(marketplace.router, prefix="/api/v1/marketplace", tags=["Marketplace"])
app.include_router(logistics.router, prefix="/api/v1/logistics", tags=["Logistics"])
app.include_router(community_buying.router, prefix="/api/v1/community-buying", tags=["Community Buying"])
app.include_router(customers.router, prefix="/api/v1/customers", tags=["Customers"])
app.include_router(admin.router, prefix="/api/v1/admin", tags=["Admin"])
app.include_router(coupons.router, prefix="/api/v1/coupons", tags=["Coupons"])
app.include_router(complaints.router, prefix="/api/v1/complaints", tags=["Complaints"])
app.include_router(delivery_ratings.router, prefix="/api/v1/delivery-ratings", tags=["Delivery Ratings"])
app.include_router(kyc.router, prefix="/api/v1/kyc", tags=["KYC"])
app.include_router(settings_router.router, prefix="/api/v1/settings", tags=["Settings"])
from app.api.v1 import chat
app.include_router(chat.router, prefix="/api/v1/chat", tags=["Chat"])
from app.api.v1 import official
app.include_router(official.router, prefix="/api/v1/official", tags=["AgriConnect Official"])
from app.api.v1 import inventory
app.include_router(inventory.router, prefix="/api/v1/inventory", tags=["Inventory"])
from app.api.v1 import harvests
app.include_router(harvests.router, prefix="/api/v1/harvests", tags=["Harvests"])
from app.api.v1 import delivery_slots
app.include_router(delivery_slots.router, prefix="/api/v1/delivery-slots", tags=["Delivery Slots"])
from app.api.v1 import impact
app.include_router(impact.router, prefix="/api/v1/impact", tags=["Impact"])
from app.api.v1 import loyalty
app.include_router(loyalty.router, prefix="/api/v1/loyalty", tags=["Loyalty"])
from app.api.v1 import b2b
app.include_router(b2b.router, prefix="/api/v1/b2b", tags=["B2B"])
from app.api.v1 import bulk_orders
app.include_router(bulk_orders.router, prefix="/api/v1/bulk-orders", tags=["Bulk Orders"])
from app.api.v1 import batches
app.include_router(batches.router, prefix="/api/v1/batches", tags=["Batches"])
from app.api.v1 import master_crops
app.include_router(master_crops.router, prefix="/api/v1/master-crops", tags=["Master Crops"])
from app.api.v1 import subscriptions
app.include_router(subscriptions.router, prefix="/api/v1/subscriptions", tags=["Subscriptions"])
from app.api.v1 import refunds
app.include_router(refunds.router, prefix="/api/v1/refunds", tags=["Refunds"])
app.include_router(quality.router, prefix="/api/v1/quality", tags=["Quality"])
app.include_router(workflow.router, prefix="/api/v1/workflow", tags=["Workflow"])
app.include_router(education.router, prefix="/api/v1/education", tags=["Education Center"])
app.include_router(_ai_router, prefix="/api/v1/ai", tags=["AI"])

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="::",
        port=8000,
        reload=settings.DEBUG,
        http="httptools",
    )

app.include_router(settlements.router, prefix="/api/v1/settlements", tags=["Settlements"])
from app.api.v1 import local_hubs
app.include_router(local_hubs.router, prefix="/api/v1", tags=["Local Hubs"])

# Wrap the fully configured FastAPI app so CORS also covers unhandled 500
# responses. Adding CORSMiddleware with add_middleware alone places it inside
# Starlette's ServerErrorMiddleware, which can produce browser-visible
# "No Access-Control-Allow-Origin" errors when an endpoint crashes.
app = CORSMiddleware(
    app,
    allow_origins=cors_origins,
    allow_origin_regex=cors_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Keep this as the outermost ASGI wrapper. When the browser has already closed
# the transport, Starlette must not attempt to send a second 500 response.
app = DisconnectSafeASGIMiddleware(app)
