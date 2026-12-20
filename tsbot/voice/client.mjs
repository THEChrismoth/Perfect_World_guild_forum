import { uploadIcon } from '@honeybbq/teamspeak/file/classic'
import { createInterface } from 'node:readline'
import { Client, generateIdentity, parseIdentity, subscribeAllChannels } from '@honeybbq/teamspeak/client'
import { createResolver } from './resolver.mjs'

const input = createInterface({ input: process.stdin })
const subscriptions = new Set()
let client
let server
const send = data => process.stdout.write(JSON.stringify(data, (_, v) =>
  typeof v === 'bigint' ? String(v) : v) + '\n')

async function start(cfg) {
  if (cfg.action === 'identity') return { identity: (await generateIdentity(10)).export() }
  const host = cfg.host.includes(':') ? '[' + cfg.host + ']' : cfg.host
  client = new Client(parseIdentity(cfg.identity), host + ':' + cfg.port, cfg.nickname, {
    resolver: createResolver(cfg),
    serverPassword: cfg.voice_password || undefined,
  })
  client.on('channelSubscribed', e => subscriptions.add(e.channelID))
  client.on('channelUnsubscribed', e => subscriptions.delete(e.channelID))
  client.on('channelDeleted', e => subscriptions.delete(e.channelID))
  client.on('disconnected', () => process.exit(1))
  await client.connect({ signal: AbortSignal.timeout(25000) })
  await client.view.whenReady()
  const raw = client.view.server.raw
  server = {
    virtualserver_unique_identifier: client.serverCapabilities.serverUID || 'voice:' + host + ':' + cfg.port + ':' + raw.virtualserver_created,
    virtualserver_default_server_group: raw.virtualserver_default_server_group,
    uid: client.uid,
    nickname: cfg.nickname,
  }
  await subscribeAllChannels(client)
  client.on('channelCreated', () => subscribeAllChannels(client).catch(() => process.exit(1)))
  return server
}

async function request({cmd, line, ids, cid, params}) {
  if (client.status !== 'connected') throw new Error()
  const view = client.view
  const me = view.clients.get(client.clientID)
  if (!me) throw new Error()
  switch (cmd) {
    case 'channelcreate':
    case 'channeledit':
      return client.send({command: cmd, params: Object.entries(params), passwords: ['channel_password']})
    case 'uploadIcon':
      return String(await uploadIcon(client, Buffer.from(params.data, 'base64')))
    case 'subscribe':
      await subscribeAllChannels(client)
      return []
    case 'serverinfo': return [server]
    case 'whoami': return [{clid: String(me.id), cid: String(me.channelID)}]
    case 'clientlist':
      return [...view.clients.values()].map(c => ({
        clid: String(c.id), cid: String(c.channelID), client_type: String(c.type),
        client_nickname: c.nickname, client_unique_identifier: c.uid, client_database_id: String(c.databaseID),
      }))
    case 'channelinfo':
    case 'channellist':
      return [...view.channels.values()].filter(c => cmd !== 'channelinfo' || String(c.id) === String(cid))
        .map(c => ({cid: String(c.id), pid: String(c.parentID ?? 0), channel_name: c.name}))
    case 'channelvariable':
      return ids.map(id => {
        const c = view.channels.get(BigInt(id))
        return {cid: id, channel_topic: c.topic, channel_flag_password: c.hasPassword ? '1' : '0',
          channel_flag_are_subscribed: subscriptions.has(c.id) || client.channelID === c.id ? '1' : '0'}
      })
    default: return client.exec(line)
  }
}

for await (const line of input) {
  const timer = setTimeout(() => process.exit(1), 35000)
  try {
    const data = JSON.parse(line)
    send({result: client ? await request(data) : await start(data)})
  } catch (error) {
    send({error: Number(error.code) || -1})
  } finally {
    clearTimeout(timer)
  }
}
if (client) await client.disconnect()
