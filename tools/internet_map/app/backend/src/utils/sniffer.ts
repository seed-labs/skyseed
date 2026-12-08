import dockerode from 'dockerode';
import { LogProducer } from '../interfaces/log-producer';
import { Logger } from 'tslog';
import { SessionManager, Session } from './session-manager';

// A blank line ends the worker and its capture, releasing the Docker exec stream.
const captureCommand = ['bash', '-c', [
    'pid=; while IFS= read -rs expr; do',
    '  if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; pid=; fi',
    '  [ -n "$expr" ] || break',
    '  if [ "$expr" = all ]; then TZ=UTC tcpdump -l -e -i any -nn -p &',
    '  else TZ=UTC tcpdump -l -e -i any -nn -p "$expr" & fi',
    '  pid=$!',
    'done',
    '[ -z "$pid" ] || kill "$pid" 2>/dev/null',
].join('\n')];

export class Sniffer implements LogProducer {
    private _filters = new WeakMap<Session, string>();
    private _pending: Promise<void> = Promise.resolve();
    private _logger: Logger;
    private _listener: (nodeId: string, stdout: any) => void;
    private _capturePacketListener: (nodeId: string) => void;
    private _sessionManager: SessionManager;

    constructor(docker: dockerode) {
        this._logger = new Logger({ name: 'Sniffer' });
        this._sessionManager = new SessionManager(docker, 'Sniffer');
        this._sessionManager.on('new_session', this._listenTo.bind(this));
    }

    private _listenTo(nodeId: string, session: Session) {
        this._logger.debug(`got new session for noed ${nodeId}; attaching listener...`);

        session.stream.addListener('data', data => {
            if (this._listener) {
                this._listener(nodeId, data);
            }
            if (this._capturePacketListener) {
                this._capturePacketListener(nodeId);
            }
        });
    }

    sniff(nodes: string[], expr: string): Promise<void> {
        const update = this._pending.then(() => this._apply(nodes, expr));
        this._pending = update.catch(() => {});
        return update;
    }

    private async _apply(nodes: string[], expr: string) {
        const opened: Session[] = [];
        const sessions: Session[] = [];
        let next = 0;
        let failure: Error;
        const worker = async () => {
            while (!failure && next < nodes.length) {
                const id = nodes[next++];
                const existing = this._sessionManager.getExisting(id);
                if (!expr || existing) {
                    if (existing) sessions.push(existing);
                    continue;
                }
                try {
                    const session = await this._sessionManager.getSession(id, captureCommand);
                    opened.push(session);
                    sessions.push(session);
                } catch (error) {
                    failure = error;
                }
            }
        };

        // Apply the filter only after all requested Docker exec channels are ready.
        await Promise.all(Array.from({length: Math.min(8, nodes.length)}, worker));
        const changed: Session[] = [];
        try {
            if (failure) throw failure;
            for (const session of sessions) {
                if (!expr) session.stream.end('\r');
                else if (this._filters.get(session) !== expr) {
                    await this._write(session, expr);
                    changed.push(session);
                }
            }
        } catch (error) {
            for (const session of opened) session.stream.end('\r');
            for (const session of changed) {
                const previous = this._filters.get(session);
                if (previous) await this._write(session, previous).catch(() => session.stream.destroy());
            }
            throw error;
        }
        for (const session of sessions) this._filters.set(session, expr);
    }

    private _write(session: Session, expr: string): Promise<void> {
        return new Promise((resolve, reject) => {
            session.stream.write(expr + '\r', error => error ? reject(error) : resolve());
        });
    }

    setListener(listener: (nodeId: string, stdout: any) => void) {
        this._listener = listener;
    }

    setCapturePacketListener(listener: (nodeId: string) => void) {
        this._capturePacketListener = listener;
    }

    clearListener() {
        this._listener = undefined;
    }

    getLoggers(): Logger[] {
        return [this._logger, this._sessionManager.getLoggers()[0]];
    }
}