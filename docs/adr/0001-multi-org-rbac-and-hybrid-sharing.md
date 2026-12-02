# Multi-Organization 4-Role Tenancy with Hybrid Resource Sharing

Status: accepted

We adopt a lightweight multi-organization (`Organization`) model with a 4-role capability hierarchy (`Super Admin` > `Org Admin` > `Teacher` > `Student`) and hybrid resource visibility: `Problem Bank` problems support `Platform Public` cross-organization sharing alongside `Org Only` and `Private` scopes, while `Code Templates`, `Discussions`, `Class` rosters, `Assignment`s, `Contest`s, and `Teaching Board` rooms remain strictly isolated per `Organization`.

## Considered Options

- **Single-institution 3-role RBAC**: Simpler initially, but blocks onboarding multiple schools or OI teams onto one deployment without duplicating infrastructure or leaking private rosters.
- **Strict multi-tenant silos**: Isolates every resource per organization, forcing each institution to re-import and maintain duplicate algorithm problem banks.
- **Hybrid sharing with 4-role hierarchy (chosen)**: Preserves clean tenant boundaries for students, classes, discussions, and proprietary teaching templates while letting institutions share a common problem bank; making `Org Admin` a strict superset of `Teacher` keeps small single-coach organizations frictionless.

## Consequences

- Every tenant-scoped entity (`User`, `Class`, `Assignment`, `Contest`, `Code Template`, `Discussion`) carries an `org_id` and enforces tenant checks in FastAPI dependencies, returning `404 Not Found` on cross-organization resource ID access to prevent enumeration.
- `Problem` records support three visibility levels (`Platform Public`, `Org Only`, `Private`) so teachers can author private/contest problems without leaking them across organizations.
- `username` is globally unique across the platform so login requires no organization selector and `/profile/[username]` remains unambiguous.
