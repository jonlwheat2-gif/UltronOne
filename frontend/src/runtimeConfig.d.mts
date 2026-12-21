export type RuntimeEnvironment = Record<string, string | undefined>

export const DEFAULT_BACKEND_PORT: 8765
export const DEFAULT_VITE_PORT: 5173
export const DEFAULT_VITE_PREVIEW_PORT: 4173

export function runtimePort(value: string | undefined, fallback: number, name?: string): number

export interface ViteProxyTarget {
  host: string
  port: number
  target: string
  webSocketTarget: string
}

export function viteProxyTarget(env: RuntimeEnvironment): ViteProxyTarget
export function viteListenPort(env: RuntimeEnvironment): number
export function vitePreviewPort(env: RuntimeEnvironment): number
export function viteDevelopmentHost(env: RuntimeEnvironment): string
export function viteAllowedHosts(env: RuntimeEnvironment): string[]
export function validateViteDevelopmentEnvironment(env: RuntimeEnvironment): void
export function developmentRuntimeEnvironment(
  env: RuntimeEnvironment,
  runtimeOnly?: boolean,
): { runtimeEnv: Record<string, string> }
export function validateNativeDevelopmentEnvironment(env: RuntimeEnvironment): void
