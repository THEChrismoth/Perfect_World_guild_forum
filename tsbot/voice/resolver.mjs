import { resolveSrv } from 'node:dns/promises'
import { Resolver } from '@honeybbq/teamspeak/client'

// Обработать и запоздалый отказ DNS после перехода SDK к прямому подключению.
export function createResolver(lookup = resolveSrv) {
  return new Resolver({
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
