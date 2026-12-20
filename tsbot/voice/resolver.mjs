import { resolveSrv } from 'node:dns/promises'
import { Resolver } from '@honeybbq/teamspeak/client'

// Обработать и запоздалый отказ DNS после перехода SDK к прямому подключению.
export function createResolver(config = {}, lookup = resolveSrv) {
  if (config.direct) {
    return { async resolve(addr) { return [{ addr, source: 'direct' }] } }
  }
  return new Resolver({
    nicknameLookup: config.nickname_lookup === true,
    async resolveSrv(name, { signal }) {
      if (signal.aborted) return []
      try {
        return await lookup(name)
      } catch (error) {
        if (signal.aborted || error.syscall === 'querySrv') return []
        throw error
      }
    },
  })
}
