// Remove inherited JWT literals, including Cesium's public default token.
// Runtime credentials must be configured explicitly, never baked into a bundle.
const fs = require('fs')
const path = require('path')
const directory = path.resolve(process.argv[2] || path.join(__dirname, '../dist-terminal'))
const jwt = /\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g
const quoted = /(["'])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\1/g
let removed = 0
function visit(folder) {
  for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
    const file = path.join(folder, entry.name)
    if (entry.isDirectory()) { visit(file); continue }
    if (!/\.(js|json|html)$/.test(file)) continue
    const original = fs.readFileSync(file, 'utf8')
    const sanitized = original.replace(quoted, () => { removed++; return '""' })
    if (jwt.test(sanitized)) throw new Error(`Unquoted credential-shaped JWT in ${path.relative(directory, file)}`)
    jwt.lastIndex = 0
    if (original !== sanitized) fs.writeFileSync(file, sanitized)
  }
}
visit(directory)
console.log(`terminal assets sanitized: ${removed} JWT literals removed; values not logged`)
