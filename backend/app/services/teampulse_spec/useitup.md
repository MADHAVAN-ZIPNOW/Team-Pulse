## APP B: UseItUp (owner: Abinaya Sekar)

### Purpose
Reduce household food waste by tracking what is in the kitchen, warning before it expires and suggesting recipes.

### Features (MVP only)
1. Sign up and login with email and password.
2. Add food items by typing, voice input or barcode scan, with quantity, unit and expiry date.
3. Kitchen list grouped by Fridge, Pantry, Freezer, sorted by nearest expiry.
4. Expiry alerts at 2 days before and on the day of expiry.
5. "Use first" recipes: suggests recipes using items expiring within 3 days.
6. Mark an item as Used, Wasted or Shared.
7. Share surplus: post an item (name, quantity, pickup area, pickup time) visible to nearby users and listed NGOs.
8. Monthly dashboard: items saved, items wasted, estimated rupees saved.
9. Languages: English and Tamil.

### Business rules
- Item status: active, used, wasted, shared, expired. An active item automatically becomes expired the day after its expiry date.
- Expiry date cannot be more than 5 years in the future. Quantity must be greater than 0.
- Alert times: 2 days before at 8:00 AM, and on the expiry day at 8:00 AM, in the user's local time. Maximum 1 alert per item per trigger.
- Recipe suggestions use at least one expiring item and at most 5 missing ingredients. Sort by number of expiring items used (highest first).
- Estimated money saved = sum of price of items marked Used or Shared. If no price was entered, use the default price table by category and label the figure "Estimated".
- A shared listing expires after 24 hours or at pickup time, whichever is earlier. A user can have at most 5 active listings.
- Pickup location is shown only as an area name, never an exact address, until the owner accepts a claim.
- The app must show the disclaimer on every share listing: "Check food safety before eating. UseItUp does not guarantee food quality."
- Items marked Wasted must ask for a reason: Forgot, Bought too much, Spoiled early, Did not like it.

### Database (PostgreSQL)
- users(id uuid pk, email text unique, password_hash text, name text, language text check in ('en','ta'), area text, created_at timestamptz)
- food_items(id uuid pk, user_id fk, name text, category text, location text check in ('fridge','pantry','freezer'), quantity numeric, unit text, price numeric null, expiry_date date, status text, waste_reason text null, created_at timestamptz)
- recipes(id uuid pk, title text, cuisine text, ingredients jsonb, steps jsonb, minutes int)
- share_listings(id uuid pk, item_id fk, owner_id fk users, area text, pickup_from timestamptz, pickup_until timestamptz, status text check in ('open','claimed','completed','expired'))
- claims(id uuid pk, listing_id fk, claimer_id fk users, status text check in ('requested','accepted','declined'))
- default_prices(category text pk, price_per_unit numeric)
Indexes on food_items(user_id, expiry_date, status).

### API (/api/v1)
- POST /auth/register, POST /auth/login, POST /auth/refresh
- GET/POST /items, PATCH /items/{id}, POST /items/{id}/use, POST /items/{id}/waste, DELETE /items/{id}
- GET /items/expiring?days=3
- GET /recipes/suggest
- POST /listings, GET /listings?area=, POST /listings/{id}/claim, POST /claims/{id}/accept
- GET /dashboard?month=YYYY-MM

### UI
- Colors: primary green #2E7D32, accent orange #F57C00, background #FAFFF5, surface #FFFFFF, text #212121, warning #FFA000, error #C62828.
- Fonts: Poppins (English) and Noto Sans Tamil. Body 16 sp, headings 22 sp.
- Expiry chips on items: green (more than 3 days), orange (1-3 days), red (today or expired).
- Screens: Login, Register, Kitchen, Add Item, Item Detail, Recipes, Share, Dashboard, Settings.
- Exact texts (English): Kitchen title "My Kitchen"; empty state "Your kitchen is empty. Add what you bought today."; alert "{item} expires in 2 days. Use it today!"; expiry-day alert "{item} expires today."; dashboard headline "You saved {n} items this month."; wasted prompt "What happened?"
- Every text must exist in en and ta files.
