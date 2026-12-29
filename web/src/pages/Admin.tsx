import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, Copy, KeyRound, Plus, ScrollText, ShieldOff, UserPlus, Users, UsersRound } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "../components/ui/Button";
import { ConfirmDialog, Modal } from "../components/ui/Dialog";
import { Badge, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, SkeletonRows, Switch, Table, Tabs, Td, Th } from "../components/ui/primitives";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { toast } from "../lib/toast";
import type { ApiKey, CreatedApiKey, Role, User } from "../lib/types";
import { copyText, formatDate, relativeTime } from "../lib/utils";

const ROLES: Role[] = ["owner", "admin", "member", "viewer"];
type TabId = "users" | "groups" | "keys" | "audit";

function GroupPicker({ value, onChange, options }: { value: string[]; onChange: (v: string[]) => void; options: string[] }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map((g) => {
        const on = value.includes(g);
        return (
          <button
            key={g}
            type="button"
            aria-pressed={on}
            onClick={() => onChange(on ? value.filter((x) => x !== g) : [...value, g])}
            className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${on ? "border-primary bg-primary/10 text-primary" : "text-muted-fg hover:border-fg/30"}`}
          >
            {g}
          </button>
        );
      })}
    </div>
  );
}

function useGroupNames() {
  const groups = useQuery({ queryKey: ["groups"], queryFn: api.listGroups });
  return { groups, names: Array.from(new Set(["public", ...(groups.data ?? []).map((g) => g.name)])) };
}

function UsersTab() {
  const qc = useQueryClient();
  const { me } = useAuth();
  const users = useQuery({ queryKey: ["users"], queryFn: api.listUsers });
  const { names } = useGroupNames();
  const [invite, setInvite] = useState(false);
  const [form, setForm] = useState({ email: "", role: "member", groups: ["public"] });
  const [editGroups, setEditGroups] = useState<User | null>(null);
  const [draftGroups, setDraftGroups] = useState<string[]>([]);

  const create = useMutation({
    mutationFn: api.createUser,
    onSuccess: (u) => {
      toast.success("User invited", u.email);
      setInvite(false);
      setForm({ email: "", role: "member", groups: ["public"] });
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Partial<User> }) => api.updateUser(id, body),
    onSuccess: () => {
      toast.success("User updated");
      setEditGroups(null);
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!/^\S+@\S+\.\S+$/.test(form.email)) return toast.error("Enter a valid email address");
    create.mutate(form);
  };

  return (
    <Card>
      <CardHeader
        title="Users"
        description="Roles decide what someone can do; groups decide which documents they can see."
        actions={<Button size="sm" onClick={() => setInvite(true)} icon={<UserPlus className="h-4 w-4" />}>Invite user</Button>}
      />
      {users.isLoading ? (
        <SkeletonRows />
      ) : !users.data?.length ? (
        <EmptyState icon={<Users className="h-6 w-6" />} title="No users yet" />
      ) : (
        <Table>
          <thead>
            <tr><Th>User</Th><Th>Role</Th><Th>Groups</Th><Th>Active</Th></tr>
          </thead>
          <tbody>
            {users.data.map((u) => {
              const self = u.id === me?.user_id;
              return (
                <tr key={u.id} className={u.disabled ? "opacity-60" : undefined}>
                  <Td>
                    <p className="font-medium">{u.email || u.id}</p>
                    <p className="text-xs text-muted-fg">{u.id}{self && " · you"}</p>
                  </Td>
                  <Td>
                    <Select
                      aria-label={`Role for ${u.email}`}
                      value={u.role}
                      disabled={self || update.isPending}
                      onChange={(e) => update.mutate({ id: u.id, body: { role: e.target.value as Role } })}
                      className="h-8 w-32 text-xs capitalize"
                    >
                      {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                    </Select>
                  </Td>
                  <Td>
                    <button
                      type="button"
                      className="flex flex-wrap gap-1 rounded-md p-1 text-left hover:bg-muted"
                      onClick={() => {
                        setEditGroups(u);
                        setDraftGroups(u.groups ?? []);
                      }}
                      aria-label={`Edit groups for ${u.email}`}
                    >
                      {(u.groups ?? []).length ? u.groups.map((g) => <Badge key={g} tone="primary">{g}</Badge>) : <span className="text-xs text-muted-fg">none</span>}
                    </button>
                  </Td>
                  <Td>
                    <Switch
                      checked={!u.disabled}
                      label={`${u.disabled ? "Enable" : "Disable"} ${u.email}`}
                      onChange={(active) => !self && update.mutate({ id: u.id, body: { disabled: !active } })}
                    />
                  </Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}

      <Modal
        open={invite}
        onClose={() => setInvite(false)}
        title="Invite a user"
        description="They sign in with SSO, or with an API key you create for them."
        footer={
          <>
            <Button variant="outline" onClick={() => setInvite(false)}>Cancel</Button>
            <Button type="submit" form="invite-form" loading={create.isPending}>Invite</Button>
          </>
        }
      >
        <form id="invite-form" onSubmit={submit} className="space-y-4">
          <Field label="Email" htmlFor="invite-email">
            <Input id="invite-email" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} placeholder="name@company.com" />
          </Field>
          <Field label="Role" htmlFor="invite-role">
            <Select id="invite-role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className="capitalize">
              {ROLES.filter((r) => r !== "owner").map((r) => <option key={r} value={r}>{r}</option>)}
            </Select>
          </Field>
          <div>
            <p className="label">Groups</p>
            <GroupPicker value={form.groups} onChange={(groups) => setForm({ ...form, groups })} options={names} />
          </div>
        </form>
      </Modal>

      <Modal
        open={!!editGroups}
        onClose={() => setEditGroups(null)}
        title={`Groups for ${editGroups?.email ?? ""}`}
        footer={
          <>
            <Button variant="outline" onClick={() => setEditGroups(null)}>Cancel</Button>
            <Button loading={update.isPending} onClick={() => editGroups && update.mutate({ id: editGroups.id, body: { groups: draftGroups } })}>Save</Button>
          </>
        }
      >
        <GroupPicker value={draftGroups} onChange={setDraftGroups} options={names} />
      </Modal>
    </Card>
  );
}

function GroupsTab() {
  const qc = useQueryClient();
  const { groups } = useGroupNames();
  const [form, setForm] = useState({ name: "", description: "" });
  const create = useMutation({
    mutationFn: api.createGroup,
    onSuccess: (g) => {
      toast.success("Group created", g.name);
      setForm({ name: "", description: "" });
      qc.invalidateQueries({ queryKey: ["groups"] });
    },
  });
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
      <Card>
        <CardHeader title="Groups" description="Documents uploaded into a group are visible only to its members. Everyone sees 'public'." />
        {groups.isLoading ? (
          <SkeletonRows />
        ) : !groups.data?.length ? (
          <EmptyState icon={<UsersRound className="h-6 w-6" />} title="No groups yet" description="Create one on the right, e.g. 'field-crew'." />
        ) : (
          <ul className="divide-y">
            {groups.data.map((g) => (
              <li key={g.id ?? g.name} className="flex items-center gap-3 px-5 py-3">
                <div className="grid h-8 w-8 place-items-center rounded-lg bg-primary/10 text-primary"><UsersRound className="h-4 w-4" /></div>
                <div>
                  <p className="text-sm font-medium">{g.name}</p>
                  <p className="text-xs text-muted-fg">{g.description || "No description"}</p>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card className="h-fit p-5">
        <h2 className="text-sm font-semibold">New group</h2>
        <form
          className="mt-4 space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (!/^[a-z0-9][a-z0-9-_]{1,40}$/.test(form.name)) return toast.error("Use lowercase letters, digits and dashes");
            create.mutate(form);
          }}
        >
          <Field label="Name" htmlFor="group-name" hint="Lowercase, e.g. field-crew">
            <Input id="group-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </Field>
          <Field label="Description" htmlFor="group-desc">
            <Input id="group-desc" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
          </Field>
          <Button type="submit" className="w-full" loading={create.isPending} icon={<Plus className="h-4 w-4" />}>Create group</Button>
        </form>
      </Card>
    </div>
  );
}

export function NewKeyReveal({ created, onDone }: { created: CreatedApiKey; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="space-y-4">
      <div className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-sm text-warning">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        Copy this key now. It is shown only once and cannot be recovered.
      </div>
      <div className="flex items-center gap-2 rounded-lg border bg-muted/50 p-2">
        <code className="min-w-0 flex-1 break-all px-1 font-mono text-sm" data-testid="new-key">{created.key}</code>
        <Button
          size="sm"
          variant="outline"
          aria-label="Copy key"
          onClick={async () => {
            if (await copyText(created.key)) {
              setCopied(true);
              toast.success("Key copied");
            }
          }}
          icon={copied ? <Check className="h-4 w-4 text-success" /> : <Copy className="h-4 w-4" />}
        >
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      <div className="flex justify-end">
        <Button onClick={onDone}>I saved it</Button>
      </div>
    </div>
  );
}

function KeysTab() {
  const qc = useQueryClient();
  const keys = useQuery({ queryKey: ["api-keys"], queryFn: api.listApiKeys });
  const { names } = useGroupNames();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedApiKey | null>(null);
  const [form, setForm] = useState({ name: "", role: "member", groups: ["public"], expires: "90" });
  const [toRevoke, setToRevoke] = useState<ApiKey | null>(null);

  const create = useMutation({
    mutationFn: api.createApiKey,
    onSuccess: (k) => {
      setCreated(k);
      qc.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeApiKey(id),
    onSuccess: () => {
      toast.success("Key revoked");
      setToRevoke(null);
      qc.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });
  const close = () => {
    setOpen(false);
    setCreated(null);
    setForm({ name: "", role: "member", groups: ["public"], expires: "90" });
  };

  return (
    <Card>
      <CardHeader
        title="API keys"
        description="For scripts, CI pipelines, the SDK and the MCP server. Keys are stored hashed."
        actions={<Button size="sm" onClick={() => setOpen(true)} icon={<KeyRound className="h-4 w-4" />}>Create key</Button>}
      />
      {keys.isLoading ? (
        <SkeletonRows />
      ) : !keys.data?.length ? (
        <EmptyState icon={<KeyRound className="h-6 w-6" />} title="No API keys" />
      ) : (
        <Table>
          <thead>
            <tr><Th>Name</Th><Th>Key</Th><Th>Role</Th><Th>Created</Th><Th>Expires</Th><Th className="text-right">Revoke</Th></tr>
          </thead>
          <tbody>
            {keys.data.map((k) => (
              <tr key={k.id} className={k.revoked ? "opacity-50" : undefined}>
                <Td className="font-medium">{k.name}</Td>
                <Td><code className="font-mono text-xs">{k.prefix}...</code></Td>
                <Td><Badge tone="primary" className="capitalize">{k.role ?? "member"}</Badge></Td>
                <Td className="text-muted-fg">{relativeTime(k.created_at)}</Td>
                <Td className="text-muted-fg">{k.expires_at ? formatDate(k.expires_at) : "never"}</Td>
                <Td className="text-right">
                  {k.revoked ? (
                    <Badge tone="danger">revoked</Badge>
                  ) : (
                    <Button variant="ghost" size="sm" className="hover:text-danger" onClick={() => setToRevoke(k)} icon={<ShieldOff className="h-3.5 w-3.5" />}>Revoke</Button>
                  )}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}

      <Modal
        open={open}
        onClose={close}
        title={created ? "Your new API key" : "Create API key"}
        footer={
          created ? undefined : (
            <>
              <Button variant="outline" onClick={close}>Cancel</Button>
              <Button type="submit" form="key-form" loading={create.isPending}>Create</Button>
            </>
          )
        }
      >
        {created ? (
          <NewKeyReveal created={created} onDone={close} />
        ) : (
          <form
            id="key-form"
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!form.name.trim()) return toast.error("Give the key a name");
              create.mutate({ name: form.name.trim(), role: form.role, groups: form.groups, expires_in_days: form.expires ? Number(form.expires) : undefined });
            }}
          >
            <Field label="Name" htmlFor="key-name" hint="Where it will be used, e.g. 'ci-pipeline'">
              <Input id="key-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Role" htmlFor="key-role">
                <Select id="key-role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className="capitalize">
                  {ROLES.filter((r) => r !== "owner").map((r) => <option key={r} value={r}>{r}</option>)}
                </Select>
              </Field>
              <Field label="Expires" htmlFor="key-exp">
                <Select id="key-exp" value={form.expires} onChange={(e) => setForm({ ...form, expires: e.target.value })}>
                  <option value="30">30 days</option>
                  <option value="90">90 days</option>
                  <option value="365">1 year</option>
                  <option value="">Never</option>
                </Select>
              </Field>
            </div>
            <div>
              <p className="label">Groups</p>
              <GroupPicker value={form.groups} onChange={(groups) => setForm({ ...form, groups })} options={names} />
            </div>
          </form>
        )}
      </Modal>
      <ConfirmDialog
        open={!!toRevoke}
        onClose={() => setToRevoke(null)}
        onConfirm={() => toRevoke && revoke.mutate(toRevoke.id)}
        loading={revoke.isPending}
        confirmLabel="Revoke"
        title={`Revoke ${toRevoke?.name}?`}
        description="Anything using this key stops working immediately."
      />
    </Card>
  );
}

function AuditTab() {
  const audit = useQuery({ queryKey: ["audit"], queryFn: api.audit });
  const [filter, setFilter] = useState("");
  const rows = (audit.data ?? []).filter((a) => !filter || JSON.stringify(a).toLowerCase().includes(filter.toLowerCase()));
  return (
    <Card>
      <CardHeader
        title="Audit log"
        description="Who did what, when. Append-only on the server."
        actions={<Input aria-label="Filter audit log" placeholder="Filter..." value={filter} onChange={(e) => setFilter(e.target.value)} className="h-8 w-44 text-xs" />}
      />
      {audit.isLoading ? (
        <SkeletonRows rows={6} />
      ) : !rows.length ? (
        <EmptyState icon={<ScrollText className="h-6 w-6" />} title="No audit events" />
      ) : (
        <Table>
          <thead>
            <tr><Th>When</Th><Th>Actor</Th><Th>Action</Th><Th>Target</Th><Th>Details</Th></tr>
          </thead>
          <tbody>
            {rows.map((a, i) => (
              <tr key={a.id ?? i}>
                <Td className="whitespace-nowrap text-muted-fg">{formatDate(a.at ?? a.created_at)}</Td>
                <Td className="font-medium">{a.actor ?? a.user_id ?? "–"}</Td>
                <Td><Badge tone="primary" className="font-mono">{a.action}</Badge></Td>
                <Td className="max-w-[200px] truncate">{a.target ?? "–"}</Td>
                <Td className="max-w-[260px] truncate font-mono text-xs text-muted-fg">{a.details && Object.keys(a.details).length ? JSON.stringify(a.details) : ""}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

export function AdminPage() {
  const [tab, setTab] = useState<TabId>("users");
  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader title="Admin" description="Manage who can use this tenant and what they can see." />
      <Tabs
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "users", label: "Users", icon: <Users className="h-4 w-4" /> },
          { id: "groups", label: "Groups", icon: <UsersRound className="h-4 w-4" /> },
          { id: "keys", label: "API keys", icon: <KeyRound className="h-4 w-4" /> },
          { id: "audit", label: "Audit log", icon: <ScrollText className="h-4 w-4" /> },
        ]}
      />
      {tab === "users" && <UsersTab />}
      {tab === "groups" && <GroupsTab />}
      {tab === "keys" && <KeysTab />}
      {tab === "audit" && <AuditTab />}
    </div>
  );
}
