import assert from 'node:assert/strict'
import { test } from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'
import { createResolver } from './resolver.mjs'

test('Сохранить выбор адреса и порта из SRV', async () => {
  const resolver = createResolver(async name => {
    assert.equal(name, '_ts3._udp.voice.example.org')
    return [{ name: 'host.example.org.', port: 9990, priority: 0, weight: 1 }]
  })
  const [result] = await resolver.resolve('voice.example.org:9987')
  assert.equal(result.addr, 'host.example.org:9990')
})

test('Пережить позднюю ошибку SRV после отмены поиска', async () => {
  const controller = new AbortController()
  let requests = 0
  const resolver = createResolver(async () => {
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
