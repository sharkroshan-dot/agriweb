# AgriConnect AI - Farm-to-Home Marketplace

A full-stack agriculture marketplace platform connecting farmers directly with customers, featuring AI-powered insights, real-time delivery tracking, and role-based dashboards.

## 🚀 Quick Start

### Prerequisites

- **Node.js** 18+ and npm/pnpm
- **Flutter** 3.16+ and Dart 3.2+
- **Python** 3.11+ and pip
- **MongoDB** 6.0+
- **Redis** 7.0+
- **Docker** & Docker Compose (recommended)

---

## 🐳 Option 1: Docker Compose (Recommended)

```bash
# Clone and navigate
cd agri

# Start all services
docker-compose up -d

# Check status
docker-compose ps

# View logs
docker-compose logs -f backend
docker-compose logs -f website
docker-compose logs -f mobile
```

**Services will be available at:**
- **Website**: http://localhost:3000
- **Backend API**: http://localhost:8000
- **API Docs**: http://localhost:8000/docs
- **MongoDB**: localhost:27017
- **Redis**: localhost:6379
- **Prometheus**: http://localhost:9090
- **Grafana**: http://localhost:3001 (admin/admin)

The development MongoDB service runs as a single-node replica set (`rs0`), which
is required for atomic B2B quote acceptance. Compose initializes the replica set
automatically before starting the backend.

---

## 💻 Option 2: Local Development

### Backend (FastAPI)

```bash
cd backend

# Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Set environment variables
cp .env.example .env
# Edit .env with your MongoDB, Redis, and API keys

# Run development server
python run.py
# Or with auto-reload (use the installed httptools parser):
python -m uvicorn app.main:app --reload --http httptools --port 8000
```

If you use a locally installed MongoDB instead of Docker, B2B batch acceptance
requires it to run as a single-node replica set. Keep your existing data and add
the following to the MongoDB configuration file. On this machine, it is
`C:\Program Files\MongoDB\Server\8.2\bin\mongod.cfg`:

```yaml
replication:
    replSetName: rs0
```

Edit the config as Administrator, then restart the Windows service from an
elevated PowerShell. Initialize the replica set once from the backend Python
environment:

```powershell
Restart-Service MongoDB
python -c "from pymongo import MongoClient; print(MongoClient('mongodb://127.0.0.1:27017').admin.command('replSetInitiate', {'_id': 'rs0', 'members': [{'_id': 0, 'host': '127.0.0.1:27017'}]}))"
python -c "from pymongo import MongoClient; h=MongoClient('mongodb://127.0.0.1:27017').admin.command('hello'); print(h.get('setName'), h.get('isWritablePrimary'))"
```

Set `MONGODB_URI` in the project-root `.env` to
`mongodb://127.0.0.1:27017/?replicaSet=rs0`. If MongoDB uses authentication,
retain your existing credentials and add `replicaSet=rs0` to its query string.
Restart the backend after the replica set reports `PRIMARY`.

### Website (Next.js 15)

```bash
cd website

# Install dependencies
npm install
# Or: pnpm install

# Set environment variables
cp .env.example .env.local
# Edit .env.local with backend URL and auth secrets

# Run development server
npm run dev
# Opens at http://localhost:3000
```

### Mobile App (Flutter)

```bash
cd mobile

# Get dependencies
flutter pub get

# Run on connected device/emulator
flutter run

# Build APK
flutter build apk --release

# Build iOS (macOS only)
flutter build ios --release
```

---

## 🔧 Environment Variables

### Backend (`backend/.env`)

```env
# Database
MONGODB_URL=mongodb://localhost:27017/agriconnect
REDIS_URL=redis://localhost:6379/0

# Security
SECRET_KEY=your-super-secret-key-change-in-production
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=7

# AI/ML
ENABLE_AI_FEATURES=true
MODEL_PATH=./models

# External APIs
RAZORPAY_KEY_ID=your-razorpay-key
RAZORPAY_KEY_SECRET=your-razorpay-secret
TWILIO_ACCOUNT_SID=your-twilio-sid
TWILIO_AUTH_TOKEN=your-twilio-token
SENDGRID_API_KEY=your-sendgrid-key

# Monitoring
PROMETHEUS_PORT=9090
GRAFANA_PORT=3001
```

### Website (`website/.env.local`)

```env
# API
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
NEXT_PUBLIC_WS_URL=ws://localhost:8000

# Auth
NEXTAUTH_URL=http://localhost:3000
NEXTAUTH_SECRET=your-nextauth-secret

# OAuth (optional)
GOOGLE_CLIENT_ID=your-google-client-id
GOOGLE_CLIENT_SECRET=your-google-client-secret
```

---

## 🔔 AgriConnect PWA, Persistent Login & Web Push

The website includes an installable PWA shell and standards-based browser push
notifications. Web Push requires HTTPS in production (localhost is permitted for
development) and explicit permission from each user.

### Website environment

Set these values in the website hosting provider:

```env
NEXTAUTH_URL=https://www.your-domain.example
NEXTAUTH_SECRET=<unique-random-secret-at-least-32-characters>
NEXT_PUBLIC_API_URL=https://api.your-domain.example/api/v1
API_URL=https://api.your-domain.example/api/v1
```

Use the same `NEXTAUTH_SECRET` on every website instance. Keep `API_URL`
server-side and set `NEXT_PUBLIC_API_URL` to the public HTTPS API base.

### Backend environment

Set these values in the backend hosting provider:

```env
ENVIRONMENT=production
DEBUG=false
JWT_SECRET=<unique-random-secret-at-least-48-characters>
JWT_REFRESH_TOKEN_EXPIRE_DAYS=30
COOKIE_SECURE=true
BACKEND_CORS_ORIGINS=https://www.your-domain.example
WEB_PUSH_VAPID_PUBLIC_KEY=<public-vapid-key>
WEB_PUSH_VAPID_PRIVATE_KEY=<private-vapid-key>
WEB_PUSH_VAPID_SUBJECT=mailto:support@your-domain.example
```

Generate a VAPID key pair with:

```bash
npx web-push generate-vapid-keys
```

Keep the private VAPID key secret. Use the same key pair on every backend
instance. Install backend production dependencies from
`backend/requirements/prod.txt` so `pywebpush` is present.

### Runtime behaviour

- Browser sessions use a 30-day NextAuth cookie and a rotating backend refresh
  token. Users remain signed in until they log out, the refresh session expires,
  or an administrator disables/revokes the account.
- Explicit Logout calls the server-side logout bridge to revoke backend access
  and refresh tokens before clearing the NextAuth cookie.
- New notifications update the bell and show an in-page toast while the website
  is open.
- Users can enable OS-level browser push from the notification bell. The service
  worker displays push notifications when no AgriConnect window is visible and
  opens the matching Messages conversation when possible.
- On iOS, users must install AgriConnect to the Home Screen and open the
  installed web app before enabling Web Push. Support requires iOS/iPadOS 16.4
  or later. Browser and operating-system settings can still block notifications.

### Production release checklist

1. Configure a real HTTPS domain and valid TLS certificates for website and API.
2. Configure production MongoDB and persistent Redis; do not use in-memory
   fallback for production token revocation or session coordination.
3. Set strong, unique `NEXTAUTH_SECRET` and `JWT_SECRET` values.
4. Set the production website/API URLs and exact CORS origin allowlist.
5. Generate and configure the VAPID key pair; never commit private keys.
6. Build and deploy the website and backend, then test login persistence,
   explicit logout, push permission, foreground toast, background push, and
   notification-to-order chat navigation on Android, iOS and desktop.
7. Confirm backups, monitoring, rate limits, and account/session revocation
   procedures before opening public registration.

## 🏗️ Project Structure

```
agri/
├── backend/                 # FastAPI backend
│   ├── app/
│   │   ├── api/            # API routes
│   │   ├── ai/             # AI/ML models
│   │   ├── models/         # Database models
│   │   ├── repositories/   # Data access layer
│   │   ├── schemas/        # Pydantic schemas
│   │   ├── services/       # Business logic
│   │   └── tasks/          # Celery background jobs
│   ├── tests/              # Pytest tests
│   └── scripts/            # Utility scripts
│
├── website/                 # Next.js 15 frontend
│   ├── app/                # App Router pages
│   │   ├── (auth)/         # Auth pages
│   │   ├── (customer)/     # Customer dashboard
│   │   ├── (farmer)/       # Farmer dashboard
│   │   ├── (delivery)/     # Delivery partner dashboard
│   │   ├── (admin)/        # Admin dashboard
│   │   ├── api/            # API routes
│   │   └── components/     # Shared components
│   ├── lib/                # Utilities, hooks, stores
│   └── public/             # Static assets
│
├── mobile/                  # Flutter mobile app
│   ├── lib/
│   │   ├── core/           # Core services, theme, router
│   │   ├── features/       # Feature modules
│   │   │   ├── customer/   # Customer screens
│   │   │   ├── farmer/     # Farmer screens
│   │   │   ├── delivery/   # Delivery screens
│   │   │   └── shared/     # Shared widgets
│   │   └── main.dart       # Entry point
│   └── assets/             # Images, fonts, translations
│
├── docker/                  # Docker configurations
│   ├── backend.Dockerfile
│   ├── website.Dockerfile
│   └── docker-compose.yml
│
└── docs/                    # Documentation
    ├── AI_ARCHITECTURE.md
    └── architecture-diagram.svg
```

---

## 🎯 Key Features

### Customer Features
- 🛒 Browse & search products with filters
- 📦 Cart & checkout with delivery/pickup
- 💳 Multiple payment methods (UPI, Card, COD)
- 📍 Real-time order tracking
- ⭐ Reviews & ratings
- 🔔 Smart notifications

### Farmer Features
- 🌾 Product management (CRUD)
- 📊 AI-powered demand forecasting
- 💰 Smart pricing recommendations
- 🚚 Delivery route optimization
- 📈 Analytics & earnings dashboard
- 🤖 AI Farm Advisor

### Delivery Partner Features
- 🗺️ Smart route planning
- 📋 Delivery job management
- 💵 Earnings & settlements
- ⭐ Ratings & performance

### Admin Features
- 👥 User management
- 📦 Product moderation
- 📊 Platform analytics
- 🎫 Coupon management
- 🔒 Security & audit logs

### AI Features
- 🔮 **Demand Prediction** - Forecast product demand
- 💰 **Smart Pricing** - AI price recommendations
- 🚚 **Route Optimization** - Delivery route planning
- 🎯 **Recommendations** - Personalized suggestions
- ⚠️ **Fraud Detection** - Risk scoring
- 📦 **Quality Inspection** - Computer vision grading
- 🎤 **Voice Assistant** - Hands-free AI interaction

---

## 🧪 Testing

### Backend Tests
```bash
cd backend
pytest                    # All tests
pytest -v                 # Verbose
pytest tests/test_ai.py   # Specific test file
pytest --cov=app          # With coverage
```

### Website Tests
```bash
cd website
npm run test              # Jest unit tests
npm run test:watch        # Watch mode
npm run cypress           # E2E tests
```

### Mobile Tests
```bash
cd mobile
flutter test              # Unit/widget tests
flutter test integration_test/  # Integration tests
```

---

## 📦 Deployment

### Production Docker Compose
```bash
cd docker
docker-compose -f docker-compose.prod.yml up -d
```

### Environment-Specific Configs
- `docker-compose.yml` - Development
- `docker-compose.prod.yml` - Production
- `docker-compose.staging.yml` - Staging

### Health Checks
```bash
# Backend
curl http://localhost:8000/health

# Website
curl http://localhost:3000/api/health

# Database
docker exec mongodb mongosh --eval "db.adminCommand('ping')"
```

---

## 🤖 AI Model Training

```bash
cd backend

# Train quality vision model
python scripts/train_quality_vision.py

# Setup all AI models
python scripts/setup_ai_models.py

# Export quality dataset
python scripts/export_quality_dataset.py
```

---

## 📚 API Documentation

- **Swagger UI**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc
- **OpenAPI JSON**: http://localhost:8000/openapi.json

### Key Endpoints

| Feature | Endpoint |
|---------|----------|
| Products | `GET /api/v1/products/search` |
| Orders | `POST /api/v1/orders` |
| AI Advisor | `GET /api/v1/farmers/me/advisor` |
| Demand Heatmap | `POST /api/v1/ai/demand-heatmap` |
| Quality Check | `POST /api/v1/ai/quality-check` |
| Voice Assistant | `POST /api/v1/ai/voice` |

---

## 🎨 UI/UX Highlights

- **Modern Design** - Tailwind CSS + Radix UI components
- **Dark Mode** - System-aware theme switching
- **Responsive** - Mobile-first, works on all devices
- **Accessible** - WCAG 2.1 AA compliant
- **Animations** - Smooth transitions with Framer Motion
- **Skeletons** - Perceived performance loading states

---

## 📱 Mobile App Features

- **Cross-platform** - iOS & Android from single codebase
- **Offline Support** - Cached data with sync
- **Push Notifications** - Firebase Cloud Messaging
- **Biometric Auth** - Fingerprint/Face ID
- **Maps Integration** - Real-time tracking
- **Camera/Scanner** - QR codes, product photos

---

## 🔐 Security

- JWT authentication with refresh tokens
- Role-based access control (RBAC)
- Rate limiting & CORS protection
- Input validation & sanitization
- Secure password hashing (bcrypt)
- OTP-based 2FA for sensitive roles
- Audit logging for all critical actions

---

## 📊 Monitoring & Observability

- **Prometheus** - Metrics collection
- **Grafana** - Dashboards & alerting
- **Structured Logging** - JSON logs
- **Health Endpoints** - `/health` on all services
- **Distributed Tracing** - OpenTelemetry ready

---

## 🤝 Contributing

1. Fork the repository
2. Create feature branch (`git checkout -b feature/amazing-feature`)
3. Commit changes (`git commit -m 'Add amazing feature'`)
4. Push to branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

### Code Style
- **Backend**: Black, isort, flake8
- **Website**: ESLint, Prettier, TypeScript strict
- **Mobile**: flutter_lints, dart format

---

## 📄 License

MIT License - see [LICENSE](LICENSE) for details.

---

## 🆘 Support

- **Documentation**: [docs/](docs/)
- **Issues**: GitHub Issues
- **Discord**: [Join our community](https://discord.gg/agriconnect)
- **Email**: support@agriconnect.ai

---

## 🙏 Acknowledgments

- Farmers who inspire this platform
- Open source community
- AI/ML researchers in agriculture

---

**Built with ❤️ for Indian Agriculture**

## Current enhancement branch

The production enhancement work is being developed on `feature/agriconnect-complete-enhancement` before merge to `main`. The branch adds CI quality gates, a role-aware AI Copilot widget, deterministic AI fallbacks, persisted forecasting models, and production implementation guidance.

### Run the website locally

```powershell
cd website
npm install
npm run dev
```

Open **http://localhost:3000**.

If the backend is running locally, create `website/.env.local` with:

```env
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
NEXTAUTH_URL=http://localhost:3000
NEXTAUTH_SECRET=replace-with-a-long-random-secret
```

### Run the backend locally

```powershell
cd backend
python -m venv venv
venv/Scripts/Activate.ps1
pip install -r requirements.txt
python run.py
```

Backend: **http://localhost:8000**  
Swagger: **http://localhost:8000/docs**

> AI features that require historical data or external providers should report unavailable or insufficient data instead of fabricating observations. Model outputs are recommendations; users remain responsible for operational decisions.


## Production-ready enhancement

The project now uses a shared production-oriented foundation across web, API, AI workers, and mobile.

### Local development
- Backend: Python **3.11** is the supported runtime. Do not use Python 3.14 for this backend environment.
- Full local stack: `docker compose up --build`
- API: `http://localhost:8000`
- Swagger: `http://localhost:8000/api/docs`
- Website: `http://localhost:3000`
- Liveness: `/health/live`
- Readiness: `/health/ready`

### AI platform
- Price prediction and demand forecasting use the existing model implementations.
- Admin training requests create persistent training jobs and dispatch Celery workers.
- Training status is stored in MongoDB instead of returning synthetic progress.
- Model registry artifacts are retained under the AI model registry.
- AI router failures are no longer silently replaced by stubs in production.

### Production configuration
Set strong values for `JWT_SECRET`, explicit `BACKEND_CORS_ORIGINS`, `ALLOWED_HOSTS`, MongoDB credentials, and MongoDB TLS before setting `DEBUG=false` or `ENVIRONMENT=production`.

### UI consistency
The website uses shared UI primitives and global design tokens for controls, cards, selection states, spacing, focus states, and brand colors. Reuse `website/app/components/ui` rather than introducing page-specific button colors.

### CI
GitHub Actions validates website lint/build, backend compilation/tests, Flutter analysis/tests, dependency auditing, and basic committed-secret hygiene.




it take more time to move to the other process for example if i fill the details after click the login button it can go the next page is correspondin login page that can display too late (take more time for the process) 

checklist 

delivery fee in buy the product

farmers : 

in the cooperative who can recieve quotation request and acept for the quotation


voice assistant page can involve to the copilot bottom right corner 

the AI Farm Advisor page have in the AI Predictions page but i want to involve the page to the crop advisor page 


problem statement 

1) the product validity is 3/4 days if the product no one can buy it what can i do for it --- solution ?????????????
        form as a blackgold as per the actual rate of waste product then sell to the farmer (low price as per the market price)


2) the delivery like a swigggy but if the user want the product particult time (they can go to outing then the reach to the house is late ) as per the user time the delivery partner deliver the product (include immediate) 





in the farmer login the order page UI is not clear and neat so change the UI in neat and clean using the user experience 


whatever the changes can made in the git https://github.com/sharkroshan-dot/agriweb/
i have use this cmmand for pull the changes into the local machine for run the project 

git checkout feature/farmer-fulfillment-order-workflow-20261002
git pull origin feature/farmer-fulfillment-order-workflow-20261002



how the AI price check is working in the create RFQ page 


again it display only one order in the fullfillment&dispatch page so check and correct it and display the all order after packing 

what are the order and what is current status and where it can display for the next process i want complete all status with pages and particular section  for the normal customer orders


why in the page they hav pickup the order in the farm only the farmer fullfillment order and that order is nearby in that case only display the order then why display all the order 

the page is mainly used to delivery the order to customer which means final delivery 

Required workflow
Inter-District Transfer

Source Warehouse → Transfer Partner → Destination Warehouse → Receive Stock → Reclassify Route
Nearby Direct Delivery

Destination Warehouse → Assign Delivery Partner → Plan Route → Customer → OTP → Delivered
Same-District Warehouse Route

Destination Warehouse → Local Hub → Confirm Receipt → Publish for Delivery → Final Delivery Partner → Customer → OTP → Delivered





farmer quote want to check with the multiple quote 






