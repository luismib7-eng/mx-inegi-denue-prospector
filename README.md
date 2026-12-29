# Mexico B2B Leads API – INEGI DENUE Business Directory (MCP-ready)

Find **Mexican businesses (B2B leads)** in **INEGI's DENUE** (Directorio Estadístico Nacional de Unidades Económicas), the official national directory of **5+ million establishments**. Search by **business activity keyword** inside a **state**, around a **GPS point (radius up to 5 km)**, or by **business / legal name (razón social)**. Filter by **employee size** and keep only businesses that publish a **phone, email or website**. Every establishment comes back as one flat, CRM-ready JSON record.

Built for **sales prospecting, lead generation, territory planning, market sizing, site selection and AI agents** (Claude, ChatGPT, Cursor) through the Apify MCP server.

- ✅ Official source: **INEGI DENUE API v1** (`www.inegi.org.mx/app/api/denue/v1/consulta/`). Public government open data, no scraping of HTML, no browser.
- ✅ **No token needed**: the Actor ships with its own INEGI token. You can still pass your own (`inegiToken`, stored encrypted, never logged).
- ✅ 1-parameter call: `{"keyword": "gasolineras"}`.
- ✅ Automatic paging (blocks of 50), de-duplication, retries with exponential backoff, 24 h response cache.
- ✅ Pay only for leads you receive. Rows removed by your filters are never charged.

## Pricing (Pay-Per-Event)

| Event | When it is charged | Price |
|---|---|---|
| `business-lead` | Each establishment saved to the dataset | **$0.003** ($3.00 per 1,000 leads) |
| `apify-actor-start` | Once per run (synthetic) | Apify default |

Typical costs: 100 restaurants in Jalisco = **$0.30**; every gas station within 3 km of a point (~20) = **$0.06**; 1,000 SMB leads with contact data = **$3.00**. A search with no matches costs nothing beyond the start event. The run stops cleanly as soon as your maximum charge per run is reached (`event_charge_limit_reached`). Platform usage is tiny: plain HTTP JSON, 256–1024 MB memory.

## Input

| Field | Type | Default | Description |
|---|---|---|---|
| `searchMode` | enum | `state` | `state` (keyword in a state / all Mexico), `radius` (keyword around lat/lon), `name` (business or legal name) |
| `keyword` | string | `todos` | Activity in Spanish: `gasolineras`, `inmobiliarias`, `restaurantes`, `despachos`, `farmacias`… Matched against name, razón social, SCIAN class, street, colonia, municipality and state. Comma-separate several words. In `name` mode: the business name, e.g. `OXXO`. |
| `stateCode` | string | – (all Mexico) | INEGI state code `01`–`32`: `09` CDMX, `14` Jalisco, `15` Edomex, `19` Nuevo León, `11` Guanajuato, `22` Querétaro |
| `latitude`, `longitude` | number | – | Center point for `radius` mode (decimal degrees) |
| `radiusMeters` | integer | `1000` | Radius for `radius` mode, max `5000` (INEGI limit) |
| `employeeSizeFilter` | string[] | `[]` | DENUE strata: `0-5`, `6-10`, `11-30`, `31-50`, `51-100`, `101-250`, `251+` |
| `onlyWithContact` | boolean | `false` | Only businesses with phone, email or website |
| `maxResults` | integer | `100` | Max leads (= max billable events), 1–10,000 |
| `inegiToken` | string (secret) | – | Optional: your own INEGI DENUE token |

### Example inputs

```json
{ "keyword": "inmobiliarias", "stateCode": "14", "employeeSizeFilter": ["6-10", "11-30", "31-50"], "onlyWithContact": true, "maxResults": 50 }
```

```json
{ "searchMode": "radius", "keyword": "gasolineras", "latitude": 20.6767, "longitude": -103.3475, "radiusMeters": 3000, "maxResults": 20 }
```

```json
{ "searchMode": "name", "keyword": "OXXO", "stateCode": "19", "maxResults": 25 }
```

## Output

One item per DENUE establishment (example built from the record published in INEGI's API guide):

```json
{
  "clee": "01001462112003932",
  "establishment_id": "6846393",
  "business_name": "50PJ1 RANCHO SANTA MONICA AGU",
  "legal_name": "CADENA COMERCIAL OXXO SA DE CV",
  "scian_activity": "Comercio al por menor en minisupers",
  "scian_code": "462112",
  "employee_stratum": "6-10",
  "address": "AVENIDA SAN ANTONIO 3",
  "neighborhood": "SANTA MONICA",
  "postal_code": "20342",
  "city_state": "AGUASCALIENTES, Aguascalientes, AGUASCALIENTES",
  "phone": null,
  "email": "atencionclientes@oxxo.com",
  "website": "www.oxxo.com",
  "latitude": 21.83731462,
  "longitude": -102.3162704,
  "distance_meters": null,
  "scraped_at": "2026-12-09T16:00:00-06:00"
}
```

### Field notes

- **`clee`** is INEGI's unique establishment key: 2-digit state + 3-digit municipality + 6-digit SCIAN class + sequence. **`scian_code`** is that SCIAN class (Sistema de Clasificación Industrial de América del Norte).
- **`employee_stratum`** is DENUE's *personal ocupado* range, not an exact headcount.
- **`phone`** is digits only (first number when several are published); **`email`** and **`website`** are lower-cased as published. Empty values are `null`.
- **`distance_meters`** is filled only in `radius` mode; results are sorted nearest first.
- **`scraped_at`** is ISO 8601 in Mexico Central Time (UTC-6).
- Data is what businesses reported to INEGI's economic census and DENUE updates; contact data is public and published by INEGI. Respect Mexican anti-spam rules (LFPDPPP, REPEP for phone marketing) when contacting leads.

## Use with AI agents (MCP)

Add the Actor to any MCP client through Apify's hosted MCP server:

```json
{
  "mcpServers": {
    "apify": {
      "url": "https://mcp.apify.com/?tools=mibaowlaw/mx-inegi-denue-prospector",
      "headers": { "Authorization": "Bearer <APIFY_TOKEN>" }
    }
  }
}
```

Then ask: *"Find 30 real estate agencies in Jalisco with 11–50 employees that have an email."* The agent only needs `keyword`, `stateCode` and maybe `employeeSizeFilter`.

## API call

```bash
curl -X POST "https://api.apify.com/v2/acts/mibaowlaw~mx-inegi-denue-prospector/run-sync-get-dataset-items?token=<APIFY_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"keyword": "restaurantes", "stateCode": "14", "maxResults": 10}'
```

## FAQ

**Do I need an INEGI token?** No. The Actor uses its own. To use your own quota, get a free token at [INEGI](https://www.inegi.org.mx/app/api/denue/tokenVerify/tokenverify.html) and pass it as `inegiToken`.

**Why fewer results than `maxResults`?** DENUE had fewer matches, or your filters removed rows. With filters on, the Actor scans up to 20× `maxResults` DENUE rows (max 20,000) to protect your budget.

**What does `keyword` match?** INEGI does a text match over name, legal name, activity class, street, colonia, municipality and state, so `restaurantes` also finds businesses on a street named "Restaurantes". Combine with `employeeSizeFilter` or check `scian_code` to refine.

**Coverage?** All 32 Mexican states, every economic sector in INEGI's DENUE.
---

## More Mexico Public Data Actors (MCP-Ready)

All Actors in this suite run on lightweight HTTP (no browser overhead), return flat JSON with ISO 8601 timestamps (`UTC-6`), and support Pay-Per-Event pricing with `Limited permissions` for AI agents via `https://mcp.apify.com`.

| Actor | Official Source | Best For | Pricing (Free Tier) |
| :--- | :--- | :--- | :--- |
| **[Mexico SAT 69-B EFOS Blacklist Checker](https://apify.com/mibaowlaw/mx-sat-69b-checker)** | SAT (Art. 69-B CFF) | RFC compliance, KYC, supplier due diligence | `$5.00 / 1,000` checks |
| **[Mexico DOF Intelligence Scraper](https://apify.com/mibaowlaw/mx-dof-intelligence-scraper)** | Diario Oficial de la Federación | Daily regulatory monitoring & clean Markdown for RAG | `$10.00 / 1,000` documents |
| **[Mexico Gas Prices API (CNE)](https://apify.com/mibaowlaw/mx-fuel-prices-cne)** | CNE (ex-CRE) Open Data | Current Magna, Premium & Diesel prices by GPS radius or state | `$2.00 / 1,000` stations |
| **[Mexico Government Tenders API (ComprasMX)](https://apify.com/mibaowlaw/mx-comprasmx-tenders-scraper)** | ComprasMX Open Data | Federal *licitaciones públicas*, CUCoP codes & deadlines | `$15.00 / 1,000` tenders |
| **[Mexico Trademark Search API (IMPI)](https://apify.com/mibaowlaw/mx-impi-trademark-monitor)** | IMPI Marcanet 2.0 | Brand clearance, Nice class lookup & expiration tracking | `$20.00 / 1,000` records |
| **[Mexico B2B Leads API (INEGI DENUE)](https://apify.com/mibaowlaw/mx-inegi-denue-prospector)** | INEGI DENUE (5M+ businesses) | B2B prospecting by SCIAN activity, state or GPS radius | `$3.00 / 1,000` leads |
| **[Mexico Gas Prices API & MCP Server](https://apify.com/mibaowlaw/mexico-gas-prices-mcp-server-live-cne-fuel-prices-by-station)** | CNE + INEGI DENUE | Price trends, price changes, city rankings and station reports for AI agents | from `$0.01` per tool call |
| **[Home Depot Mexico Scraper & API](https://apify.com/mibaowlaw/home-depot-mexico-mcp-server-prices-stock-by-store-deals)** | homedepot.com.mx public catalog | Prices, promotions and stock by store | `$2.00 / 1,000` products |

## Changelog

- **1.0** (2026-12): first release. State, radius and name modes; employee-size and contact filters; PPE `business-lead`.
## Privacy, Security & Data Handling

* **Zero external data transmission:** Your input RFCs and company names are **never** sent to third-party servers. The Actor downloads the official public SAT Art. 69-B CSV directly from `sat.gob.mx` and performs all matching locally in memory inside your isolated Apify container.
* **No data retention by the developer:** Results are written exclusively to your private Apify Dataset. The Actor developer has zero access to your inputs, RFC lists, or execution outputs.
* **Limited permissions:** Runs with Apify's `Limited permissions` mode (no access to other resources in your Apify account).
