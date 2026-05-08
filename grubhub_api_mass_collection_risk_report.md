# Grubhub API Restaurant ID and Menu Metadata Exposure

## Summary

The Grubhub public API appears to expose stable restaurant identifiers through the restaurant search listing endpoint when accessed with an anonymous bearer token. Those identifiers can then be used against the restaurant detail endpoint to retrieve restaurant and menu metadata.

In a bounded proof of concept, the Boston search endpoint returned successful responses and exposed restaurant records containing both restaurant names and IDs. A known Dunkin restaurant ID was then confirmed to work against the detail endpoint, returning menu category and item counts using an anonymous token.

This creates a risk of large-scale restaurant and menu data collection because the search API can disclose discoverable identifiers, and the detail API appears to accept those identifiers without requiring user-specific authorization.

## Affected Endpoints

Search listing endpoint:

```http
GET https://api-gtm.grubhub.com/restaurants/search/search_listing?latitude=42.3601&longitude=-71.0589&pageSize=10&pageNum=1&orderMethod=delivery
Authorization: Bearer <anonymous_token>
Accept: application/json
```

Restaurant detail endpoint:

```http
GET https://api-gtm.grubhub.com/restaurants/{restaurant_id}?hideUnavailable=false&hideChoiceCategories=true&version=4&orderType=standard
Authorization: Bearer <anonymous_token>
Accept: application/json
```

## Proof of Concept Scope

The proof of concept was intentionally bounded:

- Location tested: Boston, MA
- Coordinates: `42.3601, -71.0589`
- Pages requested: `3`
- Page size: `10`
- Total search records with ID and name observed: `30`
- No bulk collection was performed
- No full menu dump was stored

Generated evidence file:

```text
monitor/bug_bounty_search_evidence.json
```

## Observed Evidence

The search listing endpoint returned HTTP `200` for pages 1 through 3.

The response contained restaurant result objects with stable identifiers and names. Sample restaurant names observed in the bounded sample:

```text
Cosmica
Fin's Japanese Sushi & Grill
Dumpling Cafe
Parm Copley
Dino's
```

A known Dunkin restaurant ID from the local test dataset was then checked against the detail endpoint.

Observed result:

```text
Restaurant ID: 3003674
HTTP status: 200
Returned name: Dunkin'
Menu category count: 9
Menu item count: 83
```

This confirms that an anonymous token can be used to access menu metadata for a valid restaurant ID.

## Security Impact

The core issue is not limited to one restaurant. If restaurant IDs are returned by search results and can be reused against a detail endpoint, an attacker or unauthorized data broker may be able to collect large volumes of restaurant/menu metadata.

Potential impact includes:

- Large-scale collection of restaurant identifiers
- Mapping of restaurants by location, brand, and delivery availability
- Bulk retrieval of menu metadata, item names, categories, prices, availability, and option structures if exposed by the detail response
- Competitive intelligence gathering without a normal user workflow
- Creation of third-party datasets derived from Grubhub API responses
- Increased API load from automated scraping behavior
- Reduced control over partner restaurant data distribution

The behavior may be especially sensitive for chain restaurants because a collector could search across geographic areas, identify matching brand names, and then correlate those IDs with detailed menu responses.

## Abuse Scenario

An unauthorized collector could use the public search listing endpoint to discover restaurants in many geographic areas. Because the search results expose stable IDs, the collector would not need to guess IDs blindly. They could then use each discovered ID to query the detail endpoint and compile a structured dataset of restaurants and menus.

At scale, this could allow a third party to build a restaurant/menu database derived from Grubhub data using only anonymous access. The bounded test did not perform this activity, but the observed behavior suggests the API design may permit it unless server-side controls prevent high-volume use.

## Why This Matters

Restaurant and menu data may appear public in a normal consumer app, but API-level access can make collection substantially easier than intended. The difference is scale and structure:

- The API returns machine-readable JSON
- Restaurant IDs are stable and reusable
- Detail responses can expose structured menu data
- Anonymous access lowers the barrier for automated collection
- Repeated searches across coordinates could reveal broad coverage

This creates a practical path from normal search functionality to large-scale data extraction.

## Recommended Remediation

Recommended mitigations:

- Do not expose stable internal restaurant IDs unless required for the client workflow
- Use scoped, short-lived opaque identifiers for search results
- Bind restaurant detail access to a valid search/session context
- Apply stricter anonymous-token rate limits
- Add abuse detection for coordinate scanning, pagination patterns, and high-cardinality restaurant detail requests
- Limit detail responses for anonymous users to only fields required before checkout
- Consider requiring stronger authorization for full menu metadata
- Monitor for bulk access patterns across many locations or brands
- Add response-level controls to avoid returning unnecessary internal IDs

## Suggested Severity

Suggested severity: Medium

Rationale:

The issue does not directly expose user account data or payment data. However, it may enable unauthorized large-scale collection of business, restaurant, and menu metadata through anonymous API access. The practical severity depends on whether Grubhub considers this dataset proprietary, whether pricing/availability data is included, and whether existing rate limits effectively prevent broad collection.

## Reproduction Summary

1. Obtain an anonymous bearer token through the normal public client flow.
2. Request the restaurant search listing endpoint for a bounded location and page count.
3. Observe that search result objects include restaurant names and stable IDs.
4. Use one valid restaurant ID with the restaurant detail endpoint.
5. Observe that the detail endpoint returns restaurant/menu metadata with anonymous access.

## Responsible Testing Notes

This test was intentionally limited to a small number of search pages and a small number of detail endpoint checks. No broad geographic scan, full ID enumeration, or bulk menu collection was performed.
