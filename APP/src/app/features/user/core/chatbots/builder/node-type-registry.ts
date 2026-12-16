/**
 * Chatbot node-type registry (tasks/chatbot-builder Step 13).
 *
 * Single source of truth for palette metadata (label / icon /
 * category) + graph topology (ports) + default config shape. Read
 * by the palette, the canvas, and every concrete node component.
 *
 * Node types + their exact string keys mirror the backend
 * `core/chatbots/graph.py:NODE_TYPES` set — drift breaks
 * save-time validation.
 */

export type NodeCategory = 'message' | 'action' | 'crm' | 'ai';
export type PaletteTab = 'messages' | 'actions';
export type OutputTopology = 'single' | 'labeled' | 'dynamic';

/**
 * Schema-driven form field descriptor. One field per `configSchema`
 * entry; the `NodeConfigFormComponent` renders any schema uniformly.
 *
 * `key` uses dot notation (`condition.left.path`) so nested defaults
 * flatten cleanly. Nested arrays of primitives are handled by the
 * `string_list` field; nested arrays of objects have dedicated editors
 * (`button_list`, `list_sections`); flat string maps use `key_value`.
 * `json` is a raw textarea, kept only for developer-facing fields (the
 * API Request body).
 *
 * Unit-converting fields store the backend's unit and show a friendlier
 * one: `duration` stores seconds (shown as minutes / hours / days),
 * `megabytes` stores bytes (shown as MB).
 */
export type FieldType =
  | 'text'
  | 'textarea'
  | 'number'
  | 'select'
  | 'boolean'
  | 'string_list'
  | 'multi_check'
  | 'button_list'
  | 'list_sections'
  | 'media_upload'
  | 'template_vars'
  | 'key_value'
  | 'duration'
  | 'megabytes'
  | 'json'
  | 'variable'
  | 'ref';

/** What a `ref` field points at — rendered as a searchable picker
 *  (see `BotRefOptionsService`) instead of a pasted UUID. */
export type RefSource = 'template' | 'user' | 'chatbot' | 'ai_assistant' | 'lead_stage';

export interface FieldSchema {
  key: string;
  label: string;
  type: FieldType;
  help?: string;
  placeholder?: string;
  options?: readonly { value: string; label: string }[];
  min?: number;
  max?: number;
  step?: number;
  rows?: number;
  maxLength?: number;
  /** Cap for `button_list` / `string_list` (e.g. WA text_button = 3 buttons). */
  maxItems?: number;
  /** `ref` fields: which list the picker offers. */
  ref?: RefSource;
  /** `ref` fields: label of the empty choice (stored as `null`), e.g.
   *  "Contact owner" or "Org default". */
  emptyLabel?: string;
  /** `key_value` fields: placeholders for the two inputs of a row. */
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  /** Show a red asterisk next to the label so the operator knows the
   *  backend will reject a Publish with this field empty. Purely visual —
   *  actual validation stays on the backend so the two never drift. */
  required?: boolean;
}

export interface NodeTypeMeta {
  type: string;
  label: string;
  icon: string;
  category: NodeCategory;
  paletteTab: PaletteTab;
  /** `single` = one default out edge; `labeled` = fixed named ports
   *  (answered / invalid / timeout / true / false / …); `dynamic` =
   *  one port per button/row configured on the node. */
  outputs: OutputTopology;
  /** Labelled port names for `outputs: 'labeled'` topology. */
  labels?: readonly string[];
  /** `labeled` nodes whose success path is the unlabelled default edge
   *  (kept unlabelled so bots saved before the labelled ports existed
   *  stay wired): the default port's display title, listed first. */
  defaultPortTitle?: string;
  /** `dynamic` nodes: fixed ports listed after the per-button / per-row
   *  ones (`no_match`, `session_expired`). */
  fallbackPorts?: readonly string[];
  /** Empty-state / marketing description for the palette tile. */
  hint: string;
  /** v1 gating — commerce + AI nodes are visible but their runtime
   *  is a stub (`error` port only). Frontend renders a "Beta" chip. */
  beta?: boolean;
  /** Left out of the palette (runtime not available yet). Bots that
   *  already carry the node still render it; Publish rejects it. */
  hidden?: boolean;
  /** Default config the palette drops onto the canvas. */
  defaultConfig: Record<string, unknown>;
  /** Field keys of which at least one must be filled (Send Message:
   *  text or a file). Drives the card's "Fix" badge alongside each
   *  field's own `required`; the backend enforces it on Publish. */
  requireOneOf?: readonly string[];
  /** Form fields rendered on the node card. When absent the node
   *  falls back to a raw-JSON textarea (transitional — every node
   *  gets a schema in the follow-up push). */
  configSchema?: readonly FieldSchema[];
}

// prettier-ignore
export const NODE_TYPES: readonly NodeTypeMeta[] = [
  // --- Messages tab (8) ---
  {
    type: 'send_message', label: 'Send Message', icon: 'message-square',
    category: 'message', paletteTab: 'messages', outputs: 'labeled',
    labels: ['session_expired'], defaultPortTitle: 'Next',
    hint: 'Send text, a file, or both — then move straight on.',
    requireOneOf: ['body', 'media'],
    defaultConfig: { body: '', media: null },
    configSchema: [
      { key: 'body', label: 'Message', type: 'textarea', rows: 3, maxLength: 4096,
        placeholder: 'Enter message here',
        help: 'Max 4096 characters — 1024 when a file is attached (the text becomes its caption).' },
      { key: 'media', label: 'File (optional)', type: 'media_upload',
        help: 'Image, video or document sent with the message. On email it is attached (max 10 MB).' },
    ],
  },
  {
    type: 'text_button', label: 'Text Button', icon: 'list',
    category: 'message', paletteTab: 'messages', outputs: 'dynamic',
    hint: 'Send a message with up to 3 reply buttons.',
    fallbackPorts: ['no_match', 'session_expired'],
    defaultConfig: {
      body: 'How can I help?',
      buttons: [{ id: 'yes', title: 'Yes' }, { id: 'no', title: 'No' }],
    },
    configSchema: [
      { key: 'body', label: 'Message', type: 'textarea', rows: 3, maxLength: 1024,
        placeholder: 'Enter message here', help: 'Max 1024 characters.', required: true },
      { key: 'buttons', label: 'Buttons', type: 'button_list', maxItems: 3,
        help: 'Up to 3 buttons, 20 characters each. Connect each button to its next step.',
        required: true },
    ],
  },
  {
    type: 'media_button', label: 'Media Button', icon: 'image',
    category: 'message', paletteTab: 'messages', outputs: 'dynamic',
    hint: 'Send an image / video / doc + reply buttons.',
    fallbackPorts: ['no_match', 'session_expired'],
    defaultConfig: {
      body: 'Take a look:',
      header_media: null,
      buttons: [{ id: 'yes', title: 'Yes' }, { id: 'no', title: 'No' }],
    },
    configSchema: [
      { key: 'header_media', label: 'Image, video or document', type: 'media_upload',
        required: true,
        help: 'Shown above the message. JPG / PNG up to 5 MB, MP4 up to 16 MB, PDF / Office up to 100 MB. On email it is attached (max 10 MB).' },
      { key: 'body', label: 'Message', type: 'textarea', rows: 3, maxLength: 1024, required: true },
      { key: 'buttons', label: 'Buttons', type: 'button_list', maxItems: 3, required: true,
        help: 'Up to 3 buttons, 20 characters each. Connect each button to its next step.' },
    ],
  },
  {
    type: 'list', label: 'List', icon: 'list',
    category: 'message', paletteTab: 'messages', outputs: 'dynamic',
    hint: 'Send a selectable list (up to 10 rows).',
    fallbackPorts: ['no_match', 'session_expired'],
    defaultConfig: {
      body: 'Pick one:', button_text: 'Choose',
      sections: [{ title: 'Options', rows: [
        { id: 'a', title: 'Option A' }, { id: 'b', title: 'Option B' },
      ] }],
    },
    configSchema: [
      { key: 'body', label: 'Message', type: 'textarea', rows: 2, maxLength: 1024,
        placeholder: 'Pick one:', required: true },
      { key: 'button_text', label: 'Menu button label', type: 'text', maxLength: 20,
        placeholder: 'Choose', required: true,
        help: 'The customer taps this to open the list. Max 20 characters.' },
      { key: 'sections', label: 'Options', type: 'list_sections', required: true,
        help: 'Up to 10 options in total. Connect each option to its next step.' },
    ],
  },
  {
    type: 'catalog_message', label: 'Catalog', icon: 'file-text',
    category: 'message', paletteTab: 'messages', outputs: 'single', beta: true, hidden: true,
    hint: 'WA Business Commerce catalog (requires setup).',
    defaultConfig: {},
    configSchema: [
      { key: 'body', label: 'Body', type: 'textarea', rows: 2, maxLength: 1024,
        placeholder: 'Check out our catalog:' },
      { key: 'catalog_id', label: 'Catalog ID', type: 'text',
        placeholder: 'Meta Commerce catalog ID',
        help: 'Runtime is stubbed in v1 — save the ID; wiring lands when WA Commerce setup is finished.' },
    ],
  },
  {
    type: 'single_product', label: 'Single Product', icon: 'package',
    category: 'message', paletteTab: 'messages', outputs: 'single', beta: true, hidden: true,
    hint: 'Show one product card (requires WA Commerce).',
    defaultConfig: {},
    configSchema: [
      { key: 'body', label: 'Body', type: 'textarea', rows: 2, maxLength: 1024 },
      { key: 'catalog_id', label: 'Catalog ID', type: 'text',
        placeholder: 'Meta Commerce catalog ID' },
      { key: 'product_retailer_id', label: 'Product ID', type: 'text',
        placeholder: 'Retailer product ID',
        help: 'Runtime is stubbed in v1 — see WA Commerce setup.' },
    ],
  },
  {
    type: 'multi_product', label: 'Multi Product', icon: 'package',
    category: 'message', paletteTab: 'messages', outputs: 'single', beta: true, hidden: true,
    hint: 'Show multiple products (requires WA Commerce).',
    defaultConfig: {},
    configSchema: [
      { key: 'body', label: 'Body', type: 'textarea', rows: 2, maxLength: 1024 },
      { key: 'catalog_id', label: 'Catalog ID', type: 'text',
        placeholder: 'Meta Commerce catalog ID' },
      { key: 'product_retailer_ids', label: 'Product IDs', type: 'string_list',
        placeholder: 'Retailer product ID, press Enter', maxItems: 30,
        help: 'Up to 30 products across sections. Runtime is stubbed in v1.' },
    ],
  },
  {
    type: 'template', label: 'Template', icon: 'file-text',
    category: 'message', paletteTab: 'messages', outputs: 'labeled',
    labels: ['failed'], defaultPortTitle: 'Sent',
    hint: 'Send an approved WhatsApp template (works after the 24h window).',
    defaultConfig: { template_id: '', variables: {} },
    configSchema: [
      { key: 'template_id', label: 'Template', type: 'ref', ref: 'template', required: true,
        emptyLabel: '— Choose a template —',
        help: 'WhatsApp templates approved by Meta. Use one to message a customer more than 24 hours after their last reply.' },
      { key: 'variables', label: 'Variables', type: 'template_vars' },
    ],
  },

  // --- Actions tab · Ask-* (4) ---
  {
    type: 'ask_question', label: 'Ask Question', icon: 'pencil',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['answered', 'invalid', 'timeout'],
    hint: 'Ask, validate, save the answer to a contact / lead field.',
    defaultConfig: {
      prompt: "What's your name?", save_to: 'contact.full_name',
      expected_format: 'text', max_retries: 2, timeout_seconds: 79200,
      retry_message: "Sorry, I didn't catch that — please try again.",
    },
    configSchema: [
      { key: 'prompt', label: 'Question', type: 'textarea', rows: 2, maxLength: 1024,
        placeholder: "e.g. What's your name?", required: true },
      { key: 'save_to', label: 'Save answer to', type: 'variable',
        placeholder: 'contact.full_name', required: true,
        help: 'Pick from the variable list, or type a custom path (contact.<field> / lead.<field> / contact.custom.<key>).' },
      { key: 'expected_format', label: 'Expected format', type: 'select', options: [
        { value: 'text', label: 'Free text' }, { value: 'email', label: 'Email' },
        { value: 'phone', label: 'Phone number' }, { value: 'number', label: 'Number' },
        { value: 'date', label: 'Date' }, { value: 'datetime', label: 'Date & time' },
        { value: 'url', label: 'URL' },
      ] },
      { key: 'max_retries', label: 'Max retries on invalid', type: 'number', min: 0, max: 5, step: 1 },
      { key: 'timeout_seconds', label: 'Wait for a reply', type: 'duration',
        help: 'After this long without a reply the "Timeout" branch runs.' },
      { key: 'retry_message', label: 'Retry message', type: 'textarea', rows: 2, maxLength: 1024,
        help: 'Sent when the reply doesn\'t match the expected format.' },
    ],
  },
  {
    type: 'ask_address', label: 'Ask Address', icon: 'map-pin',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['answered', 'timeout'],
    hint: 'Ask for a postal address; parses street / city / postal.',
    defaultConfig: {
      prompt: "What's your address?", save_to: 'contact.custom.address',
      timeout_seconds: 79200,
    },
    configSchema: [
      { key: 'prompt', label: 'Question', type: 'textarea', rows: 2, maxLength: 1024 },
      { key: 'save_to', label: 'Save address to', type: 'variable',
        placeholder: 'contact.custom.address',
        help: 'Parsed street / city / postal are written under this key.' },
      { key: 'timeout_seconds', label: 'Wait for a reply', type: 'duration' },
    ],
  },
  {
    type: 'ask_location', label: 'Ask Location', icon: 'map-pin',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['answered', 'invalid', 'timeout'],
    hint: 'Ask for a geo-location (WA pin or lat, lng).',
    defaultConfig: {
      prompt: 'Where should we deliver?', save_to: 'contact.custom.location',
      timeout_seconds: 79200, max_retries: 2,
    },
    configSchema: [
      { key: 'prompt', label: 'Question', type: 'textarea', rows: 2, maxLength: 1024 },
      { key: 'save_to', label: 'Save location to', type: 'variable',
        placeholder: 'contact.custom.location',
        help: '{lat, lng} object is written under this key.' },
      { key: 'max_retries', label: 'Max retries on invalid', type: 'number', min: 0, max: 5, step: 1 },
      { key: 'timeout_seconds', label: 'Wait for a reply', type: 'duration' },
    ],
  },
  {
    type: 'ask_media', label: 'Ask Media', icon: 'paperclip',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['answered', 'invalid', 'timeout'],
    hint: 'Ask for a file / image / video upload.',
    defaultConfig: {
      prompt: 'Please upload the file.',
      save_to: 'contact.custom.uploaded_file_id',
      max_size_bytes: 10485760, allowed_types: ['image', 'document'],
      timeout_seconds: 79200, max_retries: 2,
    },
    configSchema: [
      { key: 'prompt', label: 'Question', type: 'textarea', rows: 2, maxLength: 1024 },
      { key: 'save_to', label: 'Save file ID to', type: 'variable',
        placeholder: 'contact.custom.uploaded_file_id' },
      { key: 'allowed_types', label: 'Allowed file types', type: 'multi_check', options: [
        { value: 'image', label: 'Image' }, { value: 'video', label: 'Video' },
        { value: 'document', label: 'Document' }, { value: 'audio', label: 'Audio' },
      ], help: 'Any other file type fires the "Invalid" branch.' },
      { key: 'max_size_bytes', label: 'Max file size', type: 'megabytes', min: 0.1, step: 1,
        help: 'Larger files fire the "Invalid" branch.' },
      { key: 'max_retries', label: 'Max retries on invalid', type: 'number', min: 0, max: 5, step: 1 },
      { key: 'timeout_seconds', label: 'Wait for a reply', type: 'duration' },
    ],
  },

  // --- Actions tab · Utility (5) ---
  {
    type: 'condition', label: 'Condition', icon: 'git-branch',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['true', 'false'],
    hint: 'If / else based on answers, contact, or run scope.',
    defaultConfig: {
      condition: {
        op: 'equals', left: { path: 'answers.foo' }, right: { value: '' },
      },
    },
    configSchema: [
      { key: 'condition.left.path', label: 'Left side (path)', type: 'variable',
        placeholder: 'answers.email',
        help: 'Read a value from: answers.<key>, contact.<field>, lead.<field>, run.<field>.' },
      { key: 'condition.op', label: 'Operator', type: 'select', options: [
        { value: 'equals', label: 'equals' },
        { value: 'not_equals', label: 'not equals' },
        { value: 'contains', label: 'contains' },
        { value: 'not_contains', label: 'does not contain' },
        { value: 'greater_than', label: 'greater than' },
        { value: 'less_than', label: 'less than' },
        { value: 'exists', label: 'exists' },
        { value: 'not_exists', label: 'does not exist' },
      ] },
      { key: 'condition.right.value', label: 'Right side (value)', type: 'text',
        placeholder: 'A literal to compare against',
        help: 'Ignored for "exists" / "does not exist".' },
    ],
  },
  {
    type: 'delay', label: 'Delay', icon: 'clock',
    category: 'action', paletteTab: 'actions', outputs: 'single',
    hint: 'Pause for N seconds / minutes / hours / days.',
    defaultConfig: { amount: 5, unit: 'minutes' },
    configSchema: [
      { key: 'amount', label: 'Wait for', type: 'number', min: 1, step: 1 },
      { key: 'unit', label: 'Unit', type: 'select', options: [
        { value: 'seconds', label: 'Seconds' }, { value: 'minutes', label: 'Minutes' },
        { value: 'hours', label: 'Hours' }, { value: 'days', label: 'Days' },
      ] },
    ],
  },
  {
    type: 'add_tag', label: 'Add Tag', icon: 'tag',
    category: 'action', paletteTab: 'actions', outputs: 'single',
    hint: 'Add or remove tags on the contact.',
    defaultConfig: { entity: 'contact', operation: 'add', tags: [] },
    configSchema: [
      { key: 'entity', label: 'Entity', type: 'select', options: [
        { value: 'contact', label: 'Contact' }, { value: 'lead', label: 'Lead' },
      ] },
      { key: 'operation', label: 'Operation', type: 'select', options: [
        { value: 'add', label: 'Add tags' }, { value: 'remove', label: 'Remove tags' },
      ] },
      { key: 'tags', label: 'Tags', type: 'string_list',
        placeholder: 'Type a tag, press Enter' },
    ],
  },
  {
    type: 'set_custom_field', label: 'Set Custom Field', icon: 'pencil',
    category: 'action', paletteTab: 'actions', outputs: 'single',
    hint: 'Write a static or templated value to a field.',
    defaultConfig: { save_to: 'contact.custom.', value: '' },
    configSchema: [
      { key: 'save_to', label: 'Save to field', type: 'variable',
        placeholder: 'contact.custom.lead_score',
        help: 'Format: contact.<field>, lead.<field>, or contact.custom.<key>.' },
      { key: 'value', label: 'Value', type: 'textarea', rows: 2,
        placeholder: 'A literal value or {{template.expression}}',
        help: 'Static text or a Jinja-style template referencing answers / contact / lead.' },
    ],
  },
  {
    type: 'api_request', label: 'API Request', icon: 'globe',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['success', 'error'],
    hint: 'Call an external HTTPS API (SSRF-safe).',
    defaultConfig: {
      method: 'GET', url: 'https://', headers: {},
      body_template: null, timeout_seconds: 10, capture: {},
    },
    configSchema: [
      { key: 'method', label: 'Method', type: 'select', options: [
        { value: 'GET', label: 'GET' }, { value: 'POST', label: 'POST' },
        { value: 'PUT', label: 'PUT' }, { value: 'PATCH', label: 'PATCH' },
        { value: 'DELETE', label: 'DELETE' },
      ] },
      { key: 'url', label: 'URL', type: 'text', placeholder: 'https://api.example.com/webhook',
        help: 'HTTPS only. DNS + IP resolved server-side and blocked from private ranges (SSRF-safe).' },
      { key: 'headers', label: 'Headers', type: 'key_value',
        keyPlaceholder: 'Header name', valuePlaceholder: 'Value or {{expression}}' },
      { key: 'body_template', label: 'Request body', type: 'json',
        help: 'JSON body (any shape) — or null for GET / no body. {{expressions}} allowed.' },
      { key: 'timeout_seconds', label: 'Timeout (seconds)', type: 'number', min: 1, max: 30, step: 1 },
      { key: 'capture', label: 'Save from the response', type: 'key_value',
        keyPlaceholder: 'Answer name', valuePlaceholder: '$.path.in.response',
        help: 'Each row saves one response value as answers.<name>.' },
    ],
  },

  // --- Actions tab · CRM extras (4) ---
  {
    type: 'end_bot', label: 'End Bot', icon: 'check-circle-2',
    category: 'crm', paletteTab: 'actions', outputs: 'single',
    hint: 'Cleanly end the flow + optionally mute the bot for N hours.',
    defaultConfig: {
      final_bot_message: "Thanks, we'll be in touch shortly.",
      mute_hours: 0,
    },
    configSchema: [
      { key: 'final_bot_message', label: 'Final message (optional)', type: 'textarea',
        rows: 2, maxLength: 1024,
        placeholder: "Thanks, we'll be in touch shortly.",
        help: 'Leave empty to end silently.' },
      { key: 'mute_hours', label: 'Mute bot for (hours)', type: 'number',
        min: 0, max: 720,
        help: 'Prevents the trigger from firing again on this conversation for N hours. 0 = no mute. Max 720 (30 days).' },
    ],
  },
  {
    type: 'handoff_to_human', label: 'Handoff to Human', icon: 'bot',
    category: 'crm', paletteTab: 'actions', outputs: 'single',
    hint: 'Assign the conversation to a teammate + end the bot run.',
    defaultConfig: {
      assign_mode: 'specific', user_id: null,
      final_bot_message: 'A team member will jump in shortly.',
    },
    configSchema: [
      { key: 'assign_mode', label: 'Assign to', type: 'select', options: [
        { value: 'specific', label: 'Specific teammate' },
        { value: 'round_robin', label: 'Round-robin (any available)' },
        { value: 'contact_owner', label: 'Contact owner' },
      ] },
      { key: 'user_id', label: 'Teammate', type: 'ref', ref: 'user',
        emptyLabel: '— Choose a teammate —',
        help: 'Required only when Assign to = Specific teammate.' },
      { key: 'final_bot_message', label: 'Final bot message', type: 'textarea', rows: 2,
        maxLength: 1024,
        help: 'Sent to the customer just before the run ends and the human takes over.' },
    ],
  },
  {
    type: 'create_lead', label: 'Create Lead', icon: 'target',
    category: 'crm', paletteTab: 'actions', outputs: 'labeled',
    labels: ['created', 'error'],
    hint: 'Create a lead from captured answers + contact context.',
    defaultConfig: {
      source: 'chatbot', budget_from: '', expected_close_date_from: '',
      pipeline_stage: null, custom_field_map: {},
    },
    configSchema: [
      { key: 'source', label: 'Lead label', type: 'text',
        placeholder: 'chatbot',
        help: 'Saved on the lead to show which bot captured it. Source is always Chatbot; '
          + 'a contact with an open lead gets it added there, not a second lead.' },
      { key: 'pipeline_stage', label: 'Pipeline stage', type: 'ref', ref: 'lead_stage',
        emptyLabel: 'Default first stage',
        help: 'Stage of the Leads pipeline the new lead starts in.' },
      { key: 'budget_from', label: 'Budget from (answers path)', type: 'variable',
        placeholder: 'answers.budget',
        help: 'Read budget from a prior Ask Question answer, or a contact.custom.<key>.' },
      { key: 'expected_close_date_from', label: 'Expected close date from', type: 'variable',
        placeholder: 'answers.close_date' },
      { key: 'custom_field_map', label: 'Custom fields', type: 'key_value',
        keyPlaceholder: 'Lead field key', valuePlaceholder: 'answers.budget or a value',
        help: 'Fill lead custom fields from answers, contact fields or fixed values.' },
    ],
  },
  {
    type: 'book_appointment', label: 'Book Appointment', icon: 'calendar',
    category: 'crm', paletteTab: 'actions', outputs: 'labeled',
    labels: ['booked', 'busy', 'error'],
    hint: 'Book a slot on a teammate\'s calendar.',
    defaultConfig: {
      title_template: 'Bot appointment for {{contact.full_name}}',
      duration_minutes: 30, scheduled_at_from: 'answers.slot',
      assigned_to_user_id: '',
    },
    configSchema: [
      { key: 'title_template', label: 'Title', type: 'textarea', rows: 2, maxLength: 200,
        placeholder: 'Bot appointment for {{contact.full_name}}',
        help: '{{expressions}} allowed — contact / answers / lead paths.' },
      { key: 'duration_minutes', label: 'Duration (minutes)', type: 'number', min: 5, max: 480, step: 5 },
      { key: 'scheduled_at_from', label: 'Slot from (answers path)', type: 'variable',
        placeholder: 'answers.slot',
        help: 'The answer of an earlier Ask Question step with the "Date & time" format.' },
      { key: 'assigned_to_user_id', label: 'Assigned to', type: 'ref', ref: 'user',
        emptyLabel: 'Contact owner',
        help: 'Whose calendar to check + book.' },
    ],
  },
  {
    type: 'create_task', label: 'Create Task', icon: 'target',
    category: 'crm', paletteTab: 'actions', outputs: 'labeled',
    labels: ['created', 'error'],
    hint: 'Create a follow-up task for the assignee.',
    defaultConfig: {
      title: 'Follow up with {{contact.full_name}}',
      assignee_mode: 'contact_owner', due_in_hours: 24, priority: 'medium',
    },
    configSchema: [
      { key: 'title', label: 'Task title', type: 'text', maxLength: 200,
        placeholder: 'Follow up with {{contact.full_name}}' },
      { key: 'assignee_mode', label: 'Assign to', type: 'select', options: [
        { value: 'contact_owner', label: 'Contact owner' },
        { value: 'lead_owner', label: 'Lead owner' },
        { value: 'specific', label: 'Specific teammate' },
        { value: 'bot_creator', label: 'Bot creator' },
      ] },
      { key: 'assignee_user_id', label: 'Teammate', type: 'ref', ref: 'user',
        emptyLabel: '— Choose a teammate —',
        help: 'Required only when Assign to = Specific teammate.' },
      { key: 'due_in_hours', label: 'Due in (hours)', type: 'number', min: 1, max: 720, step: 1 },
      { key: 'priority', label: 'Priority', type: 'select', options: [
        { value: 'low', label: 'Low' }, { value: 'medium', label: 'Medium' },
        { value: 'high', label: 'High' }, { value: 'urgent', label: 'Urgent' },
      ] },
    ],
  },

  // --- Actions tab · Flow + AI (3) ---
  {
    type: 'connect_flow', label: 'Connect Flow', icon: 'git-branch',
    category: 'action', paletteTab: 'actions', outputs: 'labeled',
    labels: ['error'],
    hint: 'Chain into another bot with answers passed through.',
    defaultConfig: { target_bot_id: '' },
    configSchema: [
      { key: 'target_bot_id', label: 'Target bot', type: 'ref', ref: 'chatbot', required: true,
        emptyLabel: '— Choose a bot —',
        help: 'Chain another bot. Max chain depth = 5 (guards infinite loops).' },
    ],
  },
  {
    type: 'single_ai_message', label: 'AI Message', icon: 'bot',
    category: 'ai', paletteTab: 'actions', outputs: 'labeled',
    labels: ['sent', 'error'],
    hint: 'One AI-generated reply. Bot advances to the next node afterwards — connect to End Bot if you want the bot to stop here.',
    defaultConfig: {
      system_prompt: 'You are a helpful assistant.',
      user_prompt_template: '{{run.last_inbound_text}}',
      max_tokens: 400, temperature: 0.4, save_reply_to: 'answers.ai_reply',
    },
    configSchema: [
      { key: 'system_prompt', label: 'System prompt', type: 'textarea', rows: 3, maxLength: 4000,
        placeholder: 'You are a helpful assistant.' },
      { key: 'user_prompt_template', label: 'User prompt', type: 'textarea', rows: 3, maxLength: 4000,
        placeholder: '{{run.last_inbound_text}}',
        help: 'Rendered with {{expressions}} before sending to the model.' },
      { key: 'max_tokens', label: 'Max tokens', type: 'number', min: 32, max: 4000, step: 32 },
      { key: 'temperature', label: 'Temperature', type: 'number', min: 0, max: 2, step: 0.1,
        help: '0 = deterministic, 1 = creative, 2 = wild.' },
      { key: 'save_reply_to', label: 'Save reply to', type: 'variable',
        placeholder: 'answers.ai_reply',
        help: 'Path to save the model output — use in later Ask Question / Send Message nodes.' },
    ],
  },
  {
    type: 'assign_ai_assistant', label: 'AI Assistant', icon: 'bot',
    category: 'ai', paletteTab: 'actions', outputs: 'labeled',
    labels: ['handed_off', 'error'],
    hint: 'Hand the conversation to an AI Assistant. AI keeps answering until a human takes over (or max turns is reached).',
    defaultConfig: {
      assistant_id: '',
      max_turns: 0,
    },
    configSchema: [
      { key: 'assistant_id', label: 'AI Assistant', type: 'ref', ref: 'ai_assistant',
        emptyLabel: 'First active assistant',
        help: 'Which AI Assistant takes over. "First active assistant" auto-picks one.' },
      { key: 'max_turns', label: 'Max turns (0 = unlimited)', type: 'number', min: 0, max: 100, step: 1,
        placeholder: '0',
        help: '0 = AI stays on until a human takes over (recommended). Set a positive N to force the bot back to scripted mode after N customer messages.' },
    ],
  },
] as const;

/** Display titles for port keys that read poorly when humanized. */
const PORT_TITLES: Record<string, string> = {
  no_match: 'No match',
  session_expired: 'Window closed (24h)',
};

/** Display title for an output port key (`no_match` → `No match`). */
export function portTitle(label: string): string {
  return PORT_TITLES[label] ?? humanizeKey(label);
}

/** `handed_off` → `Handed off` — display text for raw port / status keys. */
export function humanizeKey(value: string | null | undefined): string {
  if (!value) return '';
  const s = value.replace(/_/g, ' ').trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Palette label for a node type (`ask_question` → `Ask Question`). */
export function nodeTypeLabel(type: string): string {
  return getNodeType(type)?.label ?? humanizeKey(type);
}

export function getNodeType(type: string): NodeTypeMeta | undefined {
  return NODE_TYPES.find((n) => n.type === type);
}

export function nodesByTab(tab: PaletteTab): NodeTypeMeta[] {
  return NODE_TYPES.filter((n) => n.paletteTab === tab && !n.hidden);
}
