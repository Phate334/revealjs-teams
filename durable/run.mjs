// Optional Pi worker. Python owns ordering, conflict checks and Git publication.
// One immutable command snapshot per session prevents a resumed tool from
// seeing a different user's target list.
import { readFileSync } from 'node:fs'
import { BACKGROUND_CONTEXT as ctx } from '@earendil-works/chord/context'
import { createModels, createProvider, envApiKeyAuth } from '@earendil-works/pi-ai'
import { openAICompletionsApi } from '@earendil-works/pi-ai/api/openai-completions.lazy'
import {
  AssistantEntry,
  createRegistry,
  defineExtension,
  defineTool,
  GenerationTask,
  Harness,
  hook,
  ToolTask,
} from '@earendil-works/pi-durable'
import { openNodeSqliteStorage } from '@earendil-works/pi-durable/storage/sqlite/node'
import { obj, str } from '@earendil-works/pi-schema'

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
// Only expose selected content. The model never gets shell, Git or file writes.
const readSlide = defineTool({
  name: 'read_slide',
  description: '讀取指定 Slide ID 的最新 Markdown 與頁碼',
  parameters: obj({ id: str() }),
  execute: async ({ id }) => ({ output: [{ type: 'text', text: JSON.stringify(pages.get(id)) }] }),
})
registry.install(
  defineExtension({
    name: 'teams.slides',
    tools: [readSlide],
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
          if (call.name !== 'read_slide' || !pages.has(call.arguments.id))
            return { block: '未指定的 Slide ID' }
        },
      }),
    ],
  }),
)
const harness = await Harness.open(await openNodeSqliteStorage(job.db), { models, registry }, ctx)
try {
  const root = await harness.root(ctx, {
    agent: { model: { provider, modelId: job.model }, instructions: job.system, maxTurns: 8 },
  })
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
  process.stdout.write(content)
} finally {
  await harness.close(ctx)
}
