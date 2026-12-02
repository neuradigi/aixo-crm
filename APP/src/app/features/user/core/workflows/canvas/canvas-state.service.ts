import { Injectable, computed, signal } from '@angular/core';

import { WorkflowGraph, WorkflowRead, WorkflowReEnrollment } from '../workflows-api.service';
import { getNodeType } from './node-type-registry';

/**
 * Per-tab canvas state for the workflow editor.
 *
 * Signal-based store, fed by `load(workflow)` on enter and flushed by
 * `serializeGraph()` on save. Undo/redo runs off a bounded snapshot
 * stack (max 50 entries) — every mutation method `push`es the current
 * graph onto the stack BEFORE applying the change, then sets dirty.
 *
 * Coordinate system: SVG units (1px = 1 unit). `pan` is the canvas
 * translation; `zoom` is a multiplier in [0.25, 4.0]. The canvas page
 * applies them via a single SVG `<g transform="translate(...) scale(...)">`.
 *
 * Auto-save: the page schedules a 30-second timer that calls
 * `flush()` when dirty AND the workflow is in draft. The spec mirrors
 * the templates editor pattern.
 *
 * State is NOT shared across browser tabs; future polish step could add
 * a BroadcastChannel notice so a stale tab gets the "another tab edited
 * this workflow" banner.
 */

export type CanvasNode = NonNullable<WorkflowGraph['nodes']>[number];
export type CanvasEdge = NonNullable<WorkflowGraph['edges']>[number];

const MAX_UNDO = 50;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 4.0;
const DEFAULT_NODE_WIDTH = 220;
const DEFAULT_NODE_HEIGHT = 110;

function cloneGraph(graph: WorkflowGraph): WorkflowGraph {
  return {
    nodes: graph.nodes.map((n) => ({
      ...n,
      position: n.position ? { ...n.position } : undefined,
      config: n.config ? { ...n.config } : undefined,
    })),
    edges: graph.edges.map((e) => ({ ...e })),
  };
}

/** Graphs saved before `tasks/workflow-builder-contract` step 3b keep
 *  the display name in `config.label` and an editor flag in
 *  `config.__valid`; before step 6c the trigger editor also wrote
 *  `config.re_enrollment_rule`, which the engine never read (the rule
 *  lives on the workflow). Move the name onto the node and drop the
 *  rest so `config` only holds the step's settings. */
function fromSaved(graph: WorkflowGraph): WorkflowGraph {
  const cloned = cloneGraph(graph);
  return {
    nodes: cloned.nodes.map((n) => {
      if (!n.config) return n;
      const config = { ...n.config };
      const legacyLabel = config['label'];
      delete config['label'];
      delete config['__valid'];
      delete config['re_enrollment_rule'];
      // Before builder step 8 the Switch editor saved its case values
      // as `cases`, which the engine never read; they become cases.
      if (n.type === 'branch.switch' && Array.isArray(config['cases'])) {
        if (!('branches' in config)) {
          config['branches'] = (config['cases'] as unknown[])
            .filter((value): value is string => typeof value === 'string' && value !== '')
            .map((value) => ({ label: value, value }));
        }
        delete config['cases'];
      }
      if (ASSIGNMENT_TYPES.has(n.type)) dropLegacyAssignmentKeys(config);
      // Before builder step 10 the group steps saved `list_id`.
      if (GROUP_TYPES.has(n.type) && 'list_id' in config) {
        if (!('group_id' in config)) config['group_id'] = config['list_id'];
        delete config['list_id'];
      }
      if (USER_STEP_KEYS[n.type]) liftLegacyUserKeys(n.type, config);
      // The first Update field editor saved `field_key`, and a
      // `value_source` the engine never read (builder step 12).
      if (UPDATE_FIELD_TYPES.has(n.type)) {
        if ('field_key' in config && !('field_path' in config)) {
          config['field_path'] = config['field_key'];
        }
        delete config['field_key'];
        delete config['value_source'];
      }
      if (n.type === 'record.create_invoice') liftLegacyInvoiceKeys(config);
      if (TEMPLATE_SEND_TYPES.has(n.type)) liftLegacySendKeys(config);
      if (n.type === 'flow_control.call_webhook') liftLegacyWebhookKeys(config);
      // Settings the first goal / lifecycle / note editors offered but
      // the engine never read (builder step 16).
      for (const key of IGNORED_KEYS[n.type] ?? []) delete config[key];
      return {
        ...n,
        label: n.label ?? (typeof legacyLabel === 'string' ? legacyLabel : undefined),
        config,
      };
    }),
    edges: cloned.edges,
  };
}

const IGNORED_KEYS: Readonly<Record<string, readonly string[]>> = {
  'flow_control.goal': ['outcome_label'],
  'lifecycle.mark_converted': ['reason', 'conversion_reason'],
  'lifecycle.mark_unsubscribed': ['reason'],
  'record.create_note': ['entity'],
};

/** Before builder step 15 the webhook editor saved the body as
 *  `body` (the engine reads `body_template`), headers as "Name: value"
 *  lines and the success codes as a comma list. Move them onto the
 *  engine's keys; a method other than POST stays, so the step is
 *  flagged until it's switched to POST. */
function liftLegacyWebhookKeys(config: Record<string, unknown>): void {
  if (typeof config['body'] === 'string' && !('body_template' in config)) {
    config['body_template'] = config['body'];
  }
  delete config['body'];
  const headers = config['headers'];
  if (typeof headers === 'string') {
    const rows = headers
      .split('\n')
      .map((line) => line.split(':'))
      .filter((parts) => parts.length > 1 && parts[0].trim())
      .map(([name, ...rest]) => ({ name: name.trim(), value: rest.join(':').trim() }));
    if (rows.length > 0) config['headers'] = rows;
    else delete config['headers'];
  } else if (typeof headers === 'object' && headers !== null && !Array.isArray(headers)) {
    config['headers'] = Object.entries(headers).map(([name, value]) => ({
      name,
      value: String(value),
    }));
  }
  const codes = config['expected_status_codes'];
  if (typeof codes === 'string') {
    const parsed = codes
      .split(/[\s,]+/)
      .map(Number)
      .filter((code) => Number.isInteger(code) && code >= 100 && code <= 599);
    if (parsed.length > 0) config['expected_status_codes'] = parsed;
    else delete config['expected_status_codes'];
  }
  if (config['method'] === 'POST') delete config['method'];
}

const TEMPLATE_SEND_TYPES: ReadonlySet<string> = new Set([
  'send.email',
  'send.whatsapp',
  'send.sms',
]);

/** Recipient names the first send editors saved. */
const LEGACY_RECIPIENTS: Readonly<Record<string, string>> = {
  'workflow.owner.email': 'user.email',
  'lead.owner.email': 'lead.owner',
};

/** Before builder step 14 a send step could hold its recipient as
 *  `{kind, path}` (the presets), an old recipient name, and the email
 *  editor's tracking flags the engine never read. Move them onto
 *  `recipient` / `recipient_custom`. */
function liftLegacySendKeys(config: Record<string, unknown>): void {
  const recipient = config['recipient'];
  if (typeof recipient === 'object' && recipient !== null) {
    const { kind, path } = recipient as Record<string, unknown>;
    if (typeof kind === 'string') config['recipient'] = kind;
    else delete config['recipient'];
    if (typeof path === 'string' && !('recipient_custom' in config)) {
      config['recipient_custom'] = path;
    }
  } else if (typeof recipient === 'string' && LEGACY_RECIPIENTS[recipient]) {
    config['recipient'] = LEGACY_RECIPIENTS[recipient];
  }
  delete config['track_opens'];
  delete config['track_clicks'];
}

/** Before builder step 13 the invoice editor saved `template_id` /
 *  `amount` / `due_in_days` and the engine read `items` rows with
 *  `quantity` / `tax_rate` — none of it made a line. Move what can be
 *  kept onto `lines`; the rest has no place on an invoice. */
function liftLegacyInvoiceKeys(config: Record<string, unknown>): void {
  const items = config['items'];
  if (Array.isArray(items) && !('lines' in config)) {
    config['lines'] = items
      .filter((item): item is Record<string, unknown> => typeof item === 'object' && !!item)
      .map((item) => {
        const line: Record<string, unknown> = { qty: item['quantity'] ?? item['qty'] ?? 1 };
        for (const [from, to] of [
          ['description', 'description'],
          ['unit_price', 'unit_price'],
          ['tax_rate', 'tax_pct'],
          ['tax_pct', 'tax_pct'],
        ]) {
          if (typeof item[from] === 'number' || typeof item[from] === 'string') {
            line[to] = item[from];
          }
        }
        return line;
      });
  }
  const amount = config['amount'];
  const price = typeof amount === 'string' && amount.trim() ? Number(amount) : amount;
  if (!('lines' in config) && typeof price === 'number' && Number.isFinite(price)) {
    config['lines'] = [{ qty: 1, unit_price: price }];
  }
  for (const old of ['items', 'template_id', 'amount', 'due_in_days', 'currency']) {
    delete config[old];
  }
}

const UPDATE_FIELD_TYPES: ReadonlySet<string> = new Set([
  'record.update_contact_field',
  'record.update_lead_field',
]);

const GROUP_TYPES: ReadonlySet<string> = new Set([
  'tagging.add_to_list',
  'tagging.remove_from_list',
]);

/** Assignment steps with an engine contract (builder step 9). */
const ASSIGNMENT_TYPES: ReadonlySet<string> = new Set([
  'routing.round_robin',
  'routing.least_loaded',
  'routing.specific_user',
]);

/** Before builder step 9 the routing editor saved settings the engine
 *  never read (`pool_type` / `pool_value`, `fallback`, the gallery's
 *  `role` / `fallback_role`) and owner fields it didn't know. Keep what
 *  maps — a typed person, the owner field — and drop the rest so the
 *  step asks for its pool again instead of failing every save. */
function dropLegacyAssignmentKeys(config: Record<string, unknown>): void {
  const owner = {
    'lead.assigned_to': 'lead.assigned_to_id',
    'contact.assigned_to': 'contact.assigned_to_id',
  };
  const target = config['target'];
  if (typeof target === 'string' && target in owner) {
    config['target'] = owner[target as keyof typeof owner];
  }
  const typedPerson = config['specific_user_id'];
  if (typeof typedPerson === 'string' && typedPerson.trim() && !('user_id' in config)) {
    config['user_id'] = typedPerson.trim();
  }
  for (const key of [
    'pool_type',
    'pool_value',
    'specific_user_id',
    'fallback',
    'role',
    'fallback_role',
  ]) {
    delete config[key];
  }
}

/** Steps with a "which user" setting (builder step 11) → where it lives. */
const USER_STEP_KEYS: Readonly<Record<string, string>> = {
  'record.create_task': 'assignee',
  'record.create_appointment': 'assignee',
  'flow_control.notify_user': 'recipient',
};

/** Names the old editors / engine used for the user kinds. */
const LEGACY_USER_KINDS: Readonly<Record<string, string>> = {
  'lead.owner': 'lead_owner',
  lead_owner: 'lead_owner',
  'contact.assigned_to': 'contact_owner',
  'workflow.owner': 'workflow_creator',
  workflow_owner: 'workflow_creator',
};

/** Before builder step 11 the task / appointment / notify editors saved
 *  the user as a name string (`'lead.owner'`), a bare id under another
 *  key, or (appointments) hours / minutes under keys the engine didn't
 *  read. Move each onto the step's `UserRef` and canonical keys. */
function liftLegacyUserKeys(type: string, config: Record<string, unknown>): void {
  const key = USER_STEP_KEYS[type];
  const saved = config[key];
  if (typeof saved === 'string') {
    const kind = LEGACY_USER_KINDS[saved];
    const userId = config['user_id'];
    if (kind) {
      config[key] = { kind };
    } else if (saved === 'specific_user' && typeof userId === 'string' && userId) {
      config[key] = { kind: 'user', user_id: userId };
    } else {
      delete config[key];
    }
  }
  for (const idKey of ['assignee_user_id', 'assigned_to_id']) {
    const id = config[idKey];
    if (typeof id === 'string' && id && !(key in config))
      config[key] = { kind: 'user', user_id: id };
    delete config[idKey];
  }
  if (type === 'flow_control.notify_user') delete config['user_id'];
  if (type === 'record.create_appointment') {
    if (typeof config['schedule_in_hours'] === 'number' && !('start_in_hours' in config)) {
      config['start_in_hours'] = config['schedule_in_hours'];
    }
    if (typeof config['delay_days'] === 'number' && !('start_in_hours' in config)) {
      config['start_in_hours'] = (config['delay_days'] as number) * 24;
    }
    if (typeof config['duration_minutes'] === 'number' && !('duration_min' in config)) {
      config['duration_min'] = config['duration_minutes'];
    }
    for (const old of ['schedule_in_hours', 'delay_days', 'duration_minutes']) delete config[old];
  }
}

function emptyGraph(): WorkflowGraph {
  return { nodes: [], edges: [] };
}

function newNodeId(): string {
  // Sufficient uniqueness within a single workflow; the engine treats
  // node ids as opaque strings.
  return `n_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`;
}

function newEdgeId(): string {
  return `e_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`;
}

@Injectable()
export class CanvasStateService {
  // --- live state -----------------------------------------------------

  private readonly nodesSig = signal<CanvasNode[]>([]);
  private readonly edgesSig = signal<CanvasEdge[]>([]);
  private readonly selectedNodeIdSig = signal<string | null>(null);
  private readonly zoomSig = signal<number>(1);
  private readonly panSig = signal<{ x: number; y: number }>({ x: 0, y: 0 });
  private readonly dirtySig = signal<boolean>(false);
  private readonly nameSig = signal<string>('');
  private readonly stopRulesSig = signal<readonly string[]>([]);
  private readonly reEnrollmentRuleSig = signal<WorkflowReEnrollment>('once');
  private readonly statusSig = signal<WorkflowRead['status']>('draft');
  private readonly workflowIdSig = signal<string | null>(null);
  private readonly invalidNodeIdsSig = signal<ReadonlySet<string>>(new Set());

  // --- undo / redo ----------------------------------------------------

  private readonly undoStack: WorkflowGraph[] = [];
  private readonly redoStack: WorkflowGraph[] = [];
  readonly canUndo = signal<boolean>(false);
  readonly canRedo = signal<boolean>(false);

  // --- public read-only signals ---------------------------------------

  readonly nodes = this.nodesSig.asReadonly();
  readonly edges = this.edgesSig.asReadonly();
  readonly selectedNodeId = this.selectedNodeIdSig.asReadonly();
  readonly zoom = this.zoomSig.asReadonly();
  readonly pan = this.panSig.asReadonly();
  readonly dirty = this.dirtySig.asReadonly();
  readonly name = this.nameSig.asReadonly();
  /** Workflow-level "Stop this sequence when…" rule keys (saved on the
   *  workflow, not the graph; not part of undo). */
  readonly stopRules = this.stopRulesSig.asReadonly();
  /** Workflow-level re-enrolment rule — what the engine applies (saved
   *  on the workflow, not the graph; not part of undo). */
  readonly reEnrollmentRule = this.reEnrollmentRuleSig.asReadonly();
  readonly status = this.statusSig.asReadonly();
  readonly workflowId = this.workflowIdSig.asReadonly();
  /** Steps whose editor reports missing settings. Screen-only — never
   *  saved, not part of undo. */
  readonly invalidNodeIds = this.invalidNodeIdsSig.asReadonly();

  readonly selectedNode = computed<CanvasNode | null>(() => {
    const id = this.selectedNodeIdSig();
    if (id === null) return null;
    return this.nodesSig().find((n) => n.id === id) ?? null;
  });

  // --- load + serialize -----------------------------------------------

  load(workflow: WorkflowRead): void {
    const graph = fromSaved(workflow.graph ?? emptyGraph());
    this.workflowIdSig.set(workflow.id);
    this.nameSig.set(workflow.name);
    this.stopRulesSig.set(workflow.stop_rules ?? []);
    this.reEnrollmentRuleSig.set(workflow.re_enrollment_rule);
    this.statusSig.set(workflow.status);
    this.nodesSig.set(graph.nodes);
    this.edgesSig.set(graph.edges);
    this.invalidNodeIdsSig.set(new Set());
    this.selectedNodeIdSig.set(null);
    this.dirtySig.set(false);
    this.zoomSig.set(1);
    this.panSig.set({ x: 0, y: 0 });
    this.undoStack.length = 0;
    this.redoStack.length = 0;
    this.canUndo.set(false);
    this.canRedo.set(false);
  }

  loadBlank(name: string): void {
    this.workflowIdSig.set(null);
    this.nameSig.set(name);
    this.stopRulesSig.set([]);
    this.reEnrollmentRuleSig.set('once');
    this.statusSig.set('draft');
    this.nodesSig.set([]);
    this.edgesSig.set([]);
    this.invalidNodeIdsSig.set(new Set());
    this.selectedNodeIdSig.set(null);
    this.dirtySig.set(true);
    this.zoomSig.set(1);
    this.panSig.set({ x: 0, y: 0 });
    this.undoStack.length = 0;
    this.redoStack.length = 0;
    this.canUndo.set(false);
    this.canRedo.set(false);
  }

  serializeGraph(): WorkflowGraph {
    return cloneGraph({
      nodes: this.nodesSig(),
      edges: this.edgesSig(),
    });
  }

  /** Swap in a graph for preview-only — used by the version-history
   *  drawer's "View" action to render a historical version on the
   *  canvas without touching dirty/undo/redo state. The caller is
   *  responsible for snapshotting the current graph and calling
   *  `loadPreview(backup)` again when the user clicks "Back to
   *  current". */
  loadPreview(graph: WorkflowGraph): void {
    const cloned = fromSaved(graph);
    this.nodesSig.set(cloned.nodes);
    this.edgesSig.set(cloned.edges);
    this.selectedNodeIdSig.set(null);
  }

  clearDirty(): void {
    this.dirtySig.set(false);
  }

  setName(value: string): void {
    if (value === this.nameSig()) return;
    this.nameSig.set(value);
    this.dirtySig.set(true);
  }

  setStopRules(keys: readonly string[]): void {
    this.stopRulesSig.set([...keys]);
    this.dirtySig.set(true);
  }

  setReEnrollmentRule(value: WorkflowReEnrollment): void {
    if (value === this.reEnrollmentRuleSig()) return;
    this.reEnrollmentRuleSig.set(value);
    this.dirtySig.set(true);
  }

  /** The trigger step's event type, or '' when none is picked. */
  triggerEventType(): string {
    const trigger = this.nodesSig().find(
      (n) => n.type === 'trigger' || n.type.startsWith('trigger.'),
    );
    const value = trigger?.config?.['event_type'];
    return typeof value === 'string' ? value : '';
  }

  setStatus(value: WorkflowRead['status']): void {
    this.statusSig.set(value);
  }

  setWorkflowId(value: string): void {
    this.workflowIdSig.set(value);
  }

  // --- undo / redo plumbing -------------------------------------------

  private pushUndo(): void {
    const snapshot = cloneGraph({
      nodes: this.nodesSig(),
      edges: this.edgesSig(),
    });
    this.undoStack.push(snapshot);
    if (this.undoStack.length > MAX_UNDO) {
      this.undoStack.shift();
    }
    // A new mutation invalidates the redo stack.
    this.redoStack.length = 0;
    this.canUndo.set(true);
    this.canRedo.set(false);
  }

  undo(): void {
    const snapshot = this.undoStack.pop();
    if (!snapshot) return;
    const current = cloneGraph({
      nodes: this.nodesSig(),
      edges: this.edgesSig(),
    });
    this.redoStack.push(current);
    this.nodesSig.set(snapshot.nodes);
    this.edgesSig.set(snapshot.edges);
    this.dirtySig.set(true);
    this.canUndo.set(this.undoStack.length > 0);
    this.canRedo.set(true);
  }

  redo(): void {
    const snapshot = this.redoStack.pop();
    if (!snapshot) return;
    const current = cloneGraph({
      nodes: this.nodesSig(),
      edges: this.edgesSig(),
    });
    this.undoStack.push(current);
    this.nodesSig.set(snapshot.nodes);
    this.edgesSig.set(snapshot.edges);
    this.dirtySig.set(true);
    this.canUndo.set(true);
    this.canRedo.set(this.redoStack.length > 0);
  }

  // --- node mutations -------------------------------------------------

  addNode(
    type: string,
    position: { x: number; y: number },
    extras: { label?: string; config?: Record<string, unknown> } = {},
  ): CanvasNode {
    this.pushUndo();
    const nodeType = getNodeType(type);
    const node: CanvasNode = {
      id: newNodeId(),
      type,
      label: extras.label ?? nodeType?.label ?? type,
      position: { x: Math.round(position.x), y: Math.round(position.y) },
      config: { ...(nodeType?.defaultConfig ?? {}), ...(extras.config ?? {}) },
    };
    this.nodesSig.update((arr) => [...arr, node]);
    this.dirtySig.set(true);
    return node;
  }

  deleteNode(nodeId: string): void {
    if (!this.nodesSig().some((n) => n.id === nodeId)) return;
    this.pushUndo();
    this.nodesSig.update((arr) => arr.filter((n) => n.id !== nodeId));
    this.edgesSig.update((arr) => arr.filter((e) => e.source !== nodeId && e.target !== nodeId));
    this.setNodeValidity(nodeId, true);
    if (this.selectedNodeIdSig() === nodeId) {
      this.selectedNodeIdSig.set(null);
    }
    this.dirtySig.set(true);
  }

  duplicateNode(nodeId: string): CanvasNode | null {
    const src = this.nodesSig().find((n) => n.id === nodeId);
    if (!src) return null;
    this.pushUndo();
    const dup: CanvasNode = {
      id: newNodeId(),
      type: src.type,
      label: src.label,
      position: {
        x: (src.position?.x ?? 0) + 60,
        y: (src.position?.y ?? 0) + 60,
      },
      config: src.config ? { ...src.config } : {},
    };
    this.nodesSig.update((arr) => [...arr, dup]);
    this.dirtySig.set(true);
    return dup;
  }

  moveNode(nodeId: string, position: { x: number; y: number }): void {
    // Drag-end commits an undo entry; intermediate drag moves should
    // use `moveNodeLive` which mutates without pushing undo.
    if (!this.nodesSig().some((n) => n.id === nodeId)) return;
    this.pushUndo();
    this.nodesSig.update((arr) =>
      arr.map((n) =>
        n.id === nodeId
          ? {
              ...n,
              position: {
                x: Math.round(position.x),
                y: Math.round(position.y),
              },
            }
          : n,
      ),
    );
    this.dirtySig.set(true);
  }

  moveNodeLive(nodeId: string, position: { x: number; y: number }): void {
    // Drag-time live updates without undo bloat; the final drag-end
    // call uses `moveNode` to record the snapshot.
    this.nodesSig.update((arr) =>
      arr.map((n) =>
        n.id === nodeId
          ? {
              ...n,
              position: {
                x: Math.round(position.x),
                y: Math.round(position.y),
              },
            }
          : n,
      ),
    );
  }

  /** Merge `patch` into a node's config. `exitRenames` moves the node's
   *  outgoing edges from an old exit label to a new one (`null` drops
   *  them) in the same undo step — for exits that come from the config
   *  (Switch cases). */
  updateNodeConfig(
    nodeId: string,
    patch: Record<string, unknown>,
    exitRenames: ReadonlyMap<string, string | null> = new Map(),
  ): void {
    if (!this.nodesSig().some((n) => n.id === nodeId)) return;
    this.pushUndo();
    this.nodesSig.update((arr) =>
      arr.map((n) => (n.id === nodeId ? { ...n, config: { ...(n.config ?? {}), ...patch } } : n)),
    );
    if (exitRenames.size > 0) {
      this.edgesSig.update((arr) =>
        arr.flatMap((e) => {
          if (e.source !== nodeId || e.label == null || !exitRenames.has(e.label)) return [e];
          const label = exitRenames.get(e.label);
          return label == null ? [] : [{ ...e, label }];
        }),
      );
    }
    this.dirtySig.set(true);
  }

  setNodeLabel(nodeId: string, label: string): void {
    if (!this.nodesSig().some((n) => n.id === nodeId)) return;
    this.pushUndo();
    this.nodesSig.update((arr) => arr.map((n) => (n.id === nodeId ? { ...n, label } : n)));
    this.dirtySig.set(true);
  }

  setNodeValidity(nodeId: string, valid: boolean): void {
    const current = this.invalidNodeIdsSig();
    if (current.has(nodeId) !== valid) return;
    const next = new Set(current);
    if (valid) {
      next.delete(nodeId);
    } else {
      next.add(nodeId);
    }
    this.invalidNodeIdsSig.set(next);
  }

  selectNode(nodeId: string | null): void {
    this.selectedNodeIdSig.set(nodeId);
  }

  // --- edge mutations -------------------------------------------------

  addEdge(source: string, target: string, label: string | null = null): CanvasEdge | null {
    // Reject self-loops + cycles to the same target.
    if (source === target) return null;
    // Reject duplicate edges (same source/target/label).
    if (
      this.edgesSig().some(
        (e) => e.source === source && e.target === target && (e.label ?? null) === label,
      )
    ) {
      return null;
    }
    // Target must have an input port (anything but trigger nodes).
    const targetNode = this.nodesSig().find((n) => n.id === target);
    if (!targetNode) return null;
    const targetType = getNodeType(targetNode.type);
    if (targetType?.inputPorts === 0) return null;

    this.pushUndo();
    const edge: CanvasEdge = {
      id: newEdgeId(),
      source,
      target,
      label,
    };
    this.edgesSig.update((arr) => [...arr, edge]);
    this.dirtySig.set(true);
    return edge;
  }

  deleteEdge(edgeId: string): void {
    if (!this.edgesSig().some((e) => e.id === edgeId)) return;
    this.pushUndo();
    this.edgesSig.update((arr) => arr.filter((e) => e.id !== edgeId));
    this.dirtySig.set(true);
  }

  // --- camera ---------------------------------------------------------

  setZoom(zoom: number): void {
    const clamped = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom));
    this.zoomSig.set(clamped);
  }

  setPan(pan: { x: number; y: number }): void {
    this.panSig.set(pan);
  }

  fitToView(viewport: { width: number; height: number }): void {
    const nodes = this.nodesSig();
    if (nodes.length === 0) {
      this.zoomSig.set(1);
      this.panSig.set({ x: 0, y: 0 });
      return;
    }
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const n of nodes) {
      const x = n.position?.x ?? 0;
      const y = n.position?.y ?? 0;
      minX = Math.min(minX, x);
      minY = Math.min(minY, y);
      maxX = Math.max(maxX, x + DEFAULT_NODE_WIDTH);
      maxY = Math.max(maxY, y + DEFAULT_NODE_HEIGHT);
    }
    const PAD = 80;
    const contentW = maxX - minX + PAD * 2;
    const contentH = maxY - minY + PAD * 2;
    const zx = viewport.width / contentW;
    const zy = viewport.height / contentH;
    const z = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.min(zx, zy, 1)));
    const px = (viewport.width - contentW * z) / 2 - (minX - PAD) * z;
    const py = (viewport.height - contentH * z) / 2 - (minY - PAD) * z;
    this.zoomSig.set(z);
    this.panSig.set({ x: px, y: py });
  }
}
