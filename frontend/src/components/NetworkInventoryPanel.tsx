import { useEffect, useRef, useState } from 'react'
import { Activity, CheckCircle2, LoaderCircle, Network, RefreshCw, ShieldAlert, Trash2 } from 'lucide-react'
import { api } from '../api'
import type { NetworkInventory } from '../types'

interface NetworkInventoryPanelProps {
  enabled: boolean
  available: boolean
  busy: boolean
  onBusyChange: (busy: boolean) => void
  notify: (message: string, kind?: 'success' | 'error') => void
}

/** Explicit, on-demand local observation; no polling or active network probes. */
export default function NetworkInventoryPanel({ enabled, available, busy, onBusyChange, notify }: NetworkInventoryPanelProps) {
  const [includeConnections, setIncludeConnections] = useState(false)
  const [inventory, setInventory] = useState<NetworkInventory | null>(null)
  const requestSequence = useRef(0)

  useEffect(() => {
    if (enabled && available) return
    // Opting out also invalidates a request that may still be in flight.
    requestSequence.current += 1
    setIncludeConnections(false)
    setInventory(null)
    onBusyChange(false)
  }, [enabled, available, onBusyChange])

  useEffect(() => () => { requestSequence.current += 1 }, [])

  const changeConnectionChoice = (include: boolean) => {
    requestSequence.current += 1
    setIncludeConnections(include)
    setInventory(null)
    onBusyChange(false)
  }

  const readInventory = async () => {
    if (!enabled || !available || busy) return
    const sequence = ++requestSequence.current
    setInventory(null)
    onBusyChange(true)
    try {
      const result = await api.networkInventory(includeConnections)
      if (sequence !== requestSequence.current) return
      setInventory(result)
      notify(result.error ? 'Inventory returned partial local data; review the warning.' : 'Read-only local inventory captured.', result.error ? 'error' : 'success')
    } catch (error) {
      if (sequence === requestSequence.current) {
        notify(error instanceof Error ? error.message : 'Could not read local inventory.', 'error')
      }
    } finally {
      if (sequence === requestSequence.current) onBusyChange(false)
    }
  }

  const showInventory = enabled && available && inventory !== null

  return (
    <section className="panel network-inventory-panel">
      <div className="panel-heading">
        <div><div className="eyebrow">OPT-IN · READ-ONLY LOCAL OBSERVATION</div><h3>Workstation network inventory</h3></div>
        <Network size={19} />
      </div>
      <p className="network-inventory-panel__intro">
        Read local OS interface and socket tables only when you press the button. No packets, DNS queries, reachability scans, configuration changes, or security verdicts. Established connections are excluded unless you explicitly include them.
      </p>
      <div className="network-inventory-panel__controls">
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={includeConnections}
            disabled={!enabled || !available || busy}
            onChange={(event) => changeConnectionChoice(event.target.checked)}
          />
          <span>
            Include established connections
            <em>May reveal local/remote IP addresses, ports, PIDs, and process names. Changing this choice clears displayed results.</em>
          </span>
        </label>
        <button className="primary-button" disabled={!enabled || !available || busy} onClick={() => void readInventory()}>
          {busy ? <LoaderCircle className="spin" size={14} /> : <Activity size={14} />} Read local inventory
        </button>
        {showInventory && <button className="icon-button" disabled={busy} onClick={() => setInventory(null)} aria-label="Clear displayed inventory"><Trash2 size={14} /></button>}
      </div>
      {!available && <p className="form-error">psutil is unavailable in this runtime.</p>}
      {!enabled && available && (
        <p className="muted-copy">
          Enable <strong>Network auditor</strong> with the required typed approval in the capability catalog below before collecting anything. Enabling alone does not collect inventory.
        </p>
      )}
      {showInventory && (
        <div className="network-inventory-result">
          <div className="network-inventory-result__meta">
            <span><CheckCircle2 size={13} /> {inventory.mode} · active checks: {String(inventory.active_checks)}</span>
            <span>Captured {new Date(inventory.captured_at).toLocaleString()}</span>
            <span>{inventory.interfaces.length} interfaces · {inventory.listeners.length} listeners · {inventory.connections.length} connections</span>
          </div>
          {inventory.error && (
            <div className="inventory-warning"><ShieldAlert size={15} /><span>{inventory.error} Results may be incomplete; no active fallback was attempted.</span></div>
          )}
          <p className="inventory-note">{inventory.note}</p>
          {inventory.io_counters && (
            <div className="system-facts" aria-label="Cumulative operating-system interface counters">
              <span>OS sent {inventory.io_counters.bytes_sent.toLocaleString()} bytes</span>
              <span>OS received {inventory.io_counters.bytes_received.toLocaleString()} bytes</span>
              <span>Packets {inventory.io_counters.packets_sent.toLocaleString()} / {inventory.io_counters.packets_received.toLocaleString()}</span>
              <span>Errors {inventory.io_counters.errors_in + inventory.io_counters.errors_out}</span>
            </div>
          )}
          <div className="inventory-grid">
            <div>
              <h4>Interfaces</h4>
              {inventory.interfaces.length === 0 ? <p className="muted-copy">No interface data returned.</p> : inventory.interfaces.map((item) => (
                <div className="inventory-row" key={item.name}>
                  <strong>{item.name}</strong>
                  <span>{item.is_up ? 'up' : 'down'} · MTU {item.mtu || '—'}{item.speed_mbps ? ` · ${item.speed_mbps} Mbps` : ''}</span>
                  <small>{item.addresses.length ? item.addresses.map((address) => address.address).join(', ') : 'No IPv4/IPv6 address observed'}</small>
                </div>
              ))}
            </div>
            <div>
              <h4>Listening / bound sockets</h4>
              {inventory.listeners.length === 0 ? <p className="muted-copy">No listener data returned.</p> : inventory.listeners.map((item, index) => (
                <div className="inventory-row" key={`${item.protocol}-${item.address}-${item.port}-${index}`}>
                  <strong>{item.protocol} {item.address}:{item.port}</strong>
                  <span>{item.state} · {item.scope} · {item.exposure}</span>
                  <small>{item.process || 'Process unavailable'} {item.pid !== null ? `· PID ${item.pid}` : ''}</small>
                </div>
              ))}
            </div>
          </div>
          {inventory.connections_included && (
            <div className="inventory-connections">
              <h4>Established connections <span>observed, not probed</span></h4>
              {inventory.connections.length === 0 ? <p className="muted-copy">No established connections returned.</p> : inventory.connections.map((item, index) => (
                <div className="inventory-row" key={`${item.local.address}-${item.local.port}-${item.remote.address}-${item.remote.port}-${index}`}>
                  <strong>{item.protocol} {item.local.address}:{item.local.port ?? '—'} → {item.remote.address}:{item.remote.port}</strong>
                  <span>Remote class: {item.remote.scope}</span>
                  <small>{item.process || 'Process unavailable'} {item.pid !== null ? `· PID ${item.pid}` : ''}</small>
                </div>
              ))}
            </div>
          )}
          <button className="secondary-button inventory-refresh" disabled={!enabled || !available || busy} onClick={() => void readInventory()}>
            <RefreshCw size={13} /> Capture again
          </button>
        </div>
      )}
    </section>
  )
}
