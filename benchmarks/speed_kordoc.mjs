// kordoc을 매번 새로 실행하지 않고 한 프로세스에서 반복해 잰다: node speed_kordoc.mjs <kordoc 위치> <반복> <파일...>
import { pathToFileURL } from "node:url"
import { join } from "node:path"

const [root, repeat, ...files] = process.argv.slice(2)
const { parse, blocksToChunks } = await import(pathToFileURL(join(root, "dist", "index.js")).href)
const times = { chunks: [], markdown: [] }
let count = 0
for (let i = -1; i < Number(repeat); i++) {          // -1은 준비 운동
  for (const kind of ["chunks", "markdown"]) {
    const start = performance.now()
    count = kind === "chunks" ? 0 : count
    for (const file of files) {
      const result = await parse(file, { tableFormat: "gfm" })
      if (!result.success) throw new Error(`${file}: ${result.error}`)
      if (kind === "chunks") count += blocksToChunks(result.blocks, { tableFormat: "gfm" }).length
    }
    if (i >= 0) times[kind].push(performance.now() - start)
  }
}
console.log(JSON.stringify({ ...times, count }))
