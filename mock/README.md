# CEHO mock

A standalone front end for the first-version shell. It does not call the hot server. Sign-in, projects, and the admin control plane run on fixture data held in memory for the browser tab.

React 19, TypeScript, Vite, Tailwind, and React Router, the same stack as `frontend/`. Shared controls live in `src/ui`.

```bash
npm install
npm run dev
npm test
npm run build
```

The dev server listens on port 5174.

| Id | Password | Role |
| --- | --- | --- |
| `admin` | `admin` | Admin. Every project, plus the control plane. |
| `mina` | `mina` | User. Riverside, Clinic intake, Board offsite. |
| `joel` | `joel` | User. Riverside and Vendor review. |

The look follows the published Echo design system: parchment, DM Sans, one weight, square controls, and one blue pill for the primary action. A selected item is a blue box on a tint. Echo's frontend source is not vendored here.
