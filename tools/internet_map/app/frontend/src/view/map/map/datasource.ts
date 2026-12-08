import {DataSource as BaseDataSource, META_CLASS} from '@/utils/map-datasource.ts';
import type {EmulatorNode} from '@/utils/types';

export class DataSource extends BaseDataSource {
    private nodesById = new Map<string, EmulatorNode>();

    // The first Runner snapshot supplies this view's node inventory.
    protected async loadInventory() {}

    setLiveNodes(nodes: EmulatorNode[]) {
        this._nodes = nodes;
        this.nodesById = new Map(nodes.map(node => [node.Id, node]));
        this.services.clear();
        for (const node of nodes) {
            for (const service of JSON.parse(node.Labels[META_CLASS] || '[]')) {
                if (service.endsWith('Service')) this.services.add(service);
            }
        }
    }

    getNodeInfoById(id: string) { return this.nodesById.get(id); }
    get vertices() { return []; }
    get edges() { return []; }
    get groups() { return new Set<string>(); }
}
