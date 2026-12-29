import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../../lib/api";
import { toast } from "../../lib/toast";
import { Button } from "../ui/Button";
import { Card, CardHeader, Field, Input, Select } from "../ui/primitives";

export function LlmKeyCard() {
  const qc = useQueryClient();
  const current = useQuery({ queryKey: ["llm-settings"], queryFn: api.llmSettings });
  const [provider, setProvider] = useState("gemini");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const data = current.data;
  const preset = data?.providers.find((p) => p.id === provider);

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try {
      await action();
      setKey("");
      await qc.invalidateQueries();
      toast.success(done);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Request failed");
    } finally {
      setBusy(false);
    }
  };

  const save = (e: FormEvent) => {
    e.preventDefault();
    void run(() => api.saveLlm({ provider, api_key: key, model, base_url: baseUrl }), "API key saved. Answers now use this model.");
  };

  return (
    <Card>
      <CardHeader
        title="API key"
        description={
          !data
            ? "Model that writes the answers"
            : data.source === "saved"
              ? `In use: ${data.provider} / ${data.model} (key ${data.key_hint})`
              : data.provider === "fake"
                ? "No key saved. Answers quote your documents without AI."
                : `Server default: ${data.provider} / ${data.model}`
        }
      />
      <form onSubmit={save} className="space-y-4 p-5">
        <Field label="Provider" htmlFor="llm-provider">
          <Select id="llm-provider" value={provider} onChange={(e) => { setProvider(e.target.value); setModel(""); }}>
            {data?.providers.map((p) => (
              <option key={p.id} value={p.id}>{p.label}</option>
            ))}
          </Select>
        </Field>
        <Field label="API key" htmlFor="llm-key" hint="Tested first, then stored encrypted on the server. Your questions and matching passages are sent to this provider.">
          <Input id="llm-key" type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} />
        </Field>
        <Field label="Model" htmlFor="llm-model" hint="Leave empty for the default.">
          <Input id="llm-model" value={model} onChange={(e) => setModel(e.target.value)} placeholder={preset?.default_model} />
        </Field>
        {provider === "custom" && (
          <Field label="Base URL" htmlFor="llm-url">
            <Input id="llm-url" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://example.com/v1" />
          </Field>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={busy || !key.trim()} icon={<KeyRound className="h-4 w-4" />}>
            {busy ? "Testing..." : "Save key"}
          </Button>
          {data?.source === "saved" && (
            <Button type="button" variant="secondary" disabled={busy} onClick={() => void run(api.clearLlm, "API key removed")} icon={<Trash2 className="h-4 w-4" />}>
              Remove key
            </Button>
          )}
        </div>
      </form>
    </Card>
  );
}
