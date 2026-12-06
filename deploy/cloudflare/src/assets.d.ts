// Files bundled through the "rules" in wrangler.jsonc.
declare module "*.png" { const data: ArrayBuffer; export default data; }
declare module "*.svg" { const text: string; export default text; }
declare module "*.webmanifest" { const text: string; export default text; }
