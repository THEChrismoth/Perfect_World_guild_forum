import assert from 'node:assert/strict'
import { test } from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'
import { createResolver } from './resolver.mjs'

test('Сохранить выбор адреса и порта из SRV', async () => {
  const resolver = createResolver({}, async name => {
    assert.equal(name, '_ts3._udp.voice.example.org')
    return [{ name: 'host.example.org.', port: 9990, priority: 0, weight: 1 }]
  })
  const [result] = await resolver.resolve('voice.example.org:9987')
  assert.equal(result.addr, 'host.example.org:9990')
})

test('Пережить позднюю ошибку SRV после отмены поиска', async () => {
  const controller = new AbortController()
  let requests = 0
  const resolver = createResolver({}, async () => {
    requests++
    controller.abort()
    await delay(5)
    throw Object.assign(new Error('ESERVFAIL'), { syscall: 'querySrv' })
  })
  await assert.rejects(resolver.resolve('voice.example.org:9987', {
    signal: controller.signal,
  }), { name: 'AbortError' })
  await delay(20)
  assert.equal(requests, 1)
})

test('Получить адрес и нестандартный порт по имени TS3', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('192.0.2.8:9999\n'))
  const resolver = createResolver({ nickname_lookup: true })
  const [result] = await resolver.resolve('example-pw:9987')
  assert.equal(result.addr, '192.0.2.8:9999')
  assert.equal(new URL(fetch.mock.calls[0].arguments[0]).searchParams.get('name'), 'example-pw')
})

test('Оставить прежний локальный хост и явный порт без поиска имени', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('192.0.2.9:9999'))
  const srv = async () => [{ name: 'host.example.org.', port: 9988, priority: 0, weight: 1 }]
  const [legacy] = await createResolver({}, srv).resolve('teamspeak:9987')
  assert.equal(legacy.addr, 'host.example.org:9988')
  const [direct] = await createResolver({ direct: true }, srv).resolve('teamspeak:9990')
  assert.equal(direct.addr, 'teamspeak:9990')
  assert.equal(fetch.mock.callCount(), 0)
})
