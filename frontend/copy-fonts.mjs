// Copie dans static/fonts/ les seules polices nécessaires (woff2) et leurs licences.
// Lancer après « npm install » : npm run fonts
// Noto Sans Arabic (KAN-34) : sous-ensembles arabe et latin uniquement, pour lang="ar".
import { copyFileSync, mkdirSync } from "node:fs";

const FONTS = {
  poppins: { subsets: ["latin"], weights: [400, 500, 600, 700] },
  roboto: { subsets: ["latin"], weights: [400, 500, 700] },
  "noto-sans-arabic": { subsets: ["arabic", "latin"], weights: [400, 500, 600, 700] },
};
const out = "static/fonts";
mkdirSync(out, { recursive: true });
for (const [family, { subsets, weights }] of Object.entries(FONTS)) {
  const src = `node_modules/@fontsource/${family}`;
  for (const subset of subsets) {
    for (const w of weights) {
      const name = `${family}-${subset}-${w}-normal.woff2`;
      copyFileSync(`${src}/files/${name}`, `${out}/${name}`);
    }
  }
  copyFileSync(`${src}/LICENSE`, `${out}/LICENSE-${family}.txt`);
}
console.log("Polices copiées dans", out);
