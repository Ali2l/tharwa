// Page CSS must use tokens only. Fails on hex colours, rgb()/rgba() literals and px font sizes in src/pages/**/*.css (tokens.css is the one place for values).
// usage: node scripts/lint-tokens.mjs   (exit 1 on findings). rgb(var(--x) / a) with a token is allowed.
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
const walk = (d) => readdirSync(d).flatMap((f) => (statSync(join(d, f)).isDirectory() ? walk(join(d, f)) : [join(d, f)]))
let bad = 0
for (const f of walk('src/pages').filter((x) => x.endsWith('.css'))) {
  readFileSync(f, 'utf8').split('\n').forEach((line, i) => {
    const l = line.replace(/\/\*.*?\*\//g, '')
    const hits = [/#[0-9a-fA-F]{3,8}\b/, /rgba?\(\s*\d/, /font-size:\s*\d+(\.\d+)?px/, /!important/].filter((r) => r.test(l))
    if (hits.length) { bad++; console.log(`${f}:${i + 1}: ${l.trim().slice(0, 110)}`) }
  })
}
console.log(bad ? `${bad} line(s) with literals` : 'page CSS uses tokens only')
process.exit(bad ? 1 : 0)
