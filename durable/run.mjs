// One durable root conversation per deck. Python serializes submissions and publishes validated edits.
import { readFileSync } from 'node:fs'
import { BACKGROUND_CONTEXT as ctx } from '@earendil-works/chord/context'
import { createModels, createProvider, envApiKeyAuth } from '@earendil-works/pi-ai'
import { openAICompletionsApi } from '@earendil-works/pi-ai/api/openai-completions.lazy'
import {
  AssistantEntry,
  LiveDoc,
  createRegistry,
  defineExtension,
  defineTool,
  GenerationTask,
  Harness,
  hook,
  ToolTask,
} from '@earendil-works/pi-durable'
import { openNodeSqliteStorage } from '@earendil-works/pi-durable/storage/sqlite/node'
import { arr, obj, opt, str } from '@earendil-works/pi-schema'

const job = JSON.parse(readFileSync(0, 'utf8'))
const models = createModels()
const provider = 'teams'
models.setProvider(
  createProvider({
    id: provider,
    name: 'Teams',
    baseUrl: job.baseUrl,
    auth: { apiKey: envApiKeyAuth('Teams', ['TEAMS_API_KEY']) },
    api: openAICompletionsApi(),
    models: [
      {
        id: job.model,
        name: job.model,
        api: 'openai-completions',
        provider,
        baseUrl: job.baseUrl,
        reasoning: false,
        input: ['text'],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: 128000,
        maxTokens: 16384,
      },
    ],
  }),
)
const registry = createRegistry()
const pages = new Map(job.slides.map((page) => [page.id, page]))

const readSlide = defineTool({
  name: 'read_slide',
  description: '讀取指定 Slide ID 的最新 Markdown 與頁碼',
  parameters: obj({ id: str() }),
  execute: async ({ id }) => ({ output: [{ type: 'text', text: JSON.stringify(pages.get(id)) }] }),
})
const editDeck = defineTool({
  name: 'edit_deck',
  description:
    '一次送出整輪變更。edits 為變動頁面的完整 Markdown，舊頁保留 id，新頁以 new-1、new-2 等識別。remove 明列刪除的舊 id。order 可列出所有保留與新增 id 的最終順序，省略時新頁附尾。summary 簡述此次修改。',
  parameters: obj({
    summary: str(),
    edits: arr(obj({ id: str(), markdown: str() })),
    order: opt(arr(str())),
    remove: opt(arr(str())),
    priority: opt(arr(str())),
  }),
  execute: async (change) => ({
    output: [{ type: 'text', text: '已提交提案供服務驗證：' + change.summary }],
    details: { requestId: job.requestId, change },
    control: { terminate: true },
  }),
})
const discussion = job.entry.mode === 'discuss'
registry.install(
  defineExtension({
    name: 'teams.slides',
    tools: discussion ? [readSlide] : [readSlide, editDeck],
    hooks: [
      hook(GenerationTask, {
        beforeRequest({ messages }) {
          const index = messages.findLastIndex((m) => m.role === 'user')
          if (index < 0) return
          const content = job.context + '\n使用者要求：' + job.text
          return { messages: messages.map((m, i) => (i === index ? { ...m, content } : m)) }
        },
      }),
      hook(ToolTask, {
        beforeTool(call) {
          if (call.name === 'edit_deck' && !discussion) return
          if (call.name !== 'read_slide' || !pages.has(call.arguments.id))
            return { block: '未指定的 Slide ID' }
        },
      }),
    ],
  }),
)
const harness = await Harness.open(await openNodeSqliteStorage(job.db), { models, registry }, ctx)
try {
  const agent = { model: { provider, modelId: job.model }, instructions: job.system, maxTurns: 8 }
  const root = await harness.root(ctx, { agent })
  // Do not resume a timed-out run with the following member's snapshot and permissions.
  const live = await harness.snapshot(LiveDoc, root.id, ctx)
  for (const id of live?.run?.inputs ?? []) {
    const pending = await harness.submission(id, ctx)
    if ((await pending?.status(ctx))?.requestId !== job.requestId) {
      await root.abort(ctx)
      break
    }
  }
  await root.configure(agent, ctx)
  const submission = await root.submit(
    {
      type: 'input',
      requestId: job.requestId,
      content: job.text,
      entry: { kind: 'teams.command', data: job.entry },
    },
    ctx,
  )
  const settled = await submission.wait(ctx)
  if (settled.status !== 'done') throw Error('Pi 未完成要求：' + settled.reason)
  const answer = await root.commit((tx) => tx.entry(AssistantEntry, settled.answer), ctx)
  const content = answer.model[0].content
    .filter((c) => c.type === 'text')
    .map((c) => c.text)
    .join('\n')
  await root.waitForIdle(ctx)
  // Recover the accepted tool output even if Python crashed before publishing.
  const entries = await root.entries(
    { minEntryId: settled.answer, order: 'ascending' },
    100,
    undefined,
    ctx,
  )
  const changes = entries.items
    .flatMap((e) => e.model ?? [])
    .filter(
      (m) =>
        m.role === 'toolResult' &&
        !m.isError &&
        m.toolName === 'edit_deck' &&
        m.details?.requestId === job.requestId,
    )
  if (changes.length > 1) throw Error('Multiple edit proposals')
  process.stdout.write(JSON.stringify({ reply: content, change: changes[0]?.details.change }))
} finally {
  await harness.close(ctx)
}
