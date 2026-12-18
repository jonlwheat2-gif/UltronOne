import { invoke } from '@tauri-apps/api/core'

export const isNativeShell = () => Boolean((window as any).__TAURI_INTERNALS__)

export async function nativeInvoke<T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> {
  if (!isNativeShell()) throw new Error('This control is available only inside the native Windows shell.')
  return invoke<T>(command, args)
}
