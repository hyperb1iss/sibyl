'use client';

import { useCallback, useState } from 'react';
import {
  ENTRY_BUTTON,
  ENTRY_BUTTON_QUIET,
  ENTRY_LINK,
  EntryHeading,
  EntryNotice,
} from '@/components/entry/entry-parts';
import { Input } from '@/components/ui/input';
import type { SetupStatus, UpdateSettingsRequest, UpdateSettingsResponse } from '@/lib/api/admin';
import { useSettings, useUpdateSettings, useValidateApiKeys } from '@/lib/hooks/admin';

interface ApiKeysStepProps {
  initialStatus: SetupStatus | undefined;
  onBack: () => void;
  onValidated: (valid: boolean) => void;
}

export function ApiKeysStep({ initialStatus, onBack, onValidated }: ApiKeysStepProps) {
  // Form state
  const [openaiKey, setOpenaiKey] = useState('');
  const [anthropicKey, setAnthropicKey] = useState('');
  const [geminiKey, setGeminiKey] = useState('');

  // API hooks
  const { data: settings } = useSettings();
  const updateSettings = useUpdateSettings();
  const { data: validation } = useValidateApiKeys({ enabled: false });

  // Determine configuration status from settings or initial status
  const openaiConfigured =
    settings?.settings?.openai_api_key?.configured ?? initialStatus?.openai_configured ?? false;
  const anthropicConfigured =
    settings?.settings?.anthropic_api_key?.configured ??
    initialStatus?.anthropic_configured ??
    false;
  const geminiConfigured =
    settings?.settings?.gemini_api_key?.configured ?? initialStatus?.gemini_configured ?? false;
  const embeddingsConfigured = openaiConfigured || geminiConfigured;
  // Amazon Bedrock stands in for a key only on the planes actually routed to it.
  const bedrockLlm = initialStatus?.bedrock_llm ?? false;
  const bedrockEmbeddings = initialStatus?.bedrock_embeddings ?? false;
  const requiredConfigured =
    (anthropicConfigured || bedrockLlm) && (embeddingsConfigured || bedrockEmbeddings);

  // Validation status
  const openaiValid =
    updateSettings.data?.validation?.openai_api_key?.valid ??
    validation?.openai_valid ??
    initialStatus?.openai_valid;
  const anthropicValid =
    updateSettings.data?.validation?.anthropic_api_key?.valid ??
    validation?.anthropic_valid ??
    initialStatus?.anthropic_valid;
  const geminiValid =
    updateSettings.data?.validation?.gemini_api_key?.valid ??
    validation?.gemini_valid ??
    initialStatus?.gemini_valid;

  // Validation errors
  const openaiError =
    updateSettings.data?.validation?.openai_api_key?.error ?? validation?.openai_error;
  const anthropicError =
    updateSettings.data?.validation?.anthropic_api_key?.error ?? validation?.anthropic_error;
  const geminiError =
    updateSettings.data?.validation?.gemini_api_key?.error ?? validation?.gemini_error;

  const isSaving = updateSettings.isPending;
  const enteredKeyCount = [openaiKey, anthropicKey, geminiKey].filter(
    key => key.trim().length > 0
  ).length;
  const hasKeyInput = enteredKeyCount > 0;
  const { heading, lead } = keysCopy({
    llm: anthropicConfigured || bedrockLlm,
    embeddings: embeddingsConfigured || bedrockEmbeddings,
    bedrock: bedrockLlm && bedrockEmbeddings,
  });

  const handleSaveKeys = useCallback(async () => {
    const request: UpdateSettingsRequest = {};
    if (openaiKey.trim()) {
      request.openai_api_key = openaiKey.trim();
    }
    if (anthropicKey.trim()) {
      request.anthropic_api_key = anthropicKey.trim();
    }
    if (geminiKey.trim()) {
      request.gemini_api_key = geminiKey.trim();
    }
    if (geminiKey.trim() && !openaiKey.trim() && !openaiConfigured) {
      request.embedding_provider = 'gemini';
      request.graph_embedding_provider = 'gemini';
    }
    if (openaiKey.trim() && !geminiKey.trim() && !geminiConfigured) {
      request.embedding_provider = 'openai';
      request.graph_embedding_provider = 'openai';
    }

    if (Object.keys(request).length === 0) {
      return;
    }

    let result: UpdateSettingsResponse;
    try {
      result = await updateSettings.mutateAsync(request);
    } catch {
      // The mutation's error state is what the page shows.
      return;
    }
    // An accepted key leaves its field; a rejected one stays to be fixed.
    if (result.validation.openai_api_key?.valid) setOpenaiKey('');
    if (result.validation.anthropic_api_key?.valid) setAnthropicKey('');
    if (result.validation.gemini_api_key?.valid) setGeminiKey('');
  }, [openaiKey, anthropicKey, geminiKey, openaiConfigured, geminiConfigured, updateSettings]);

  const handleContinue = useCallback(() => {
    if (requiredConfigured) {
      onValidated(true);
    }
  }, [requiredConfigured, onValidated]);

  return (
    <>
      <EntryHeading focus lead={lead}>
        {heading}
      </EntryHeading>

      <div className="flex flex-col gap-6">
        {updateSettings.isError && (
          <EntryNotice tone="bad">Those didn't save. Check them and try again.</EntryNotice>
        )}
        <KeyField
          name="Anthropic"
          href="https://console.anthropic.com/settings/keys"
          placeholder="sk-ant-..."
          value={anthropicKey}
          onChange={setAnthropicKey}
          configured={anthropicConfigured}
          valid={anthropicValid}
          error={anthropicError}
          masked={settings?.settings?.anthropic_api_key?.masked}
          checking={isSaving && anthropicKey.trim().length > 0}
        />
        <div className="grid gap-6 sm:grid-cols-2">
          <KeyField
            name="OpenAI"
            href="https://platform.openai.com/api-keys"
            placeholder="sk-..."
            value={openaiKey}
            onChange={setOpenaiKey}
            configured={openaiConfigured}
            valid={openaiValid}
            error={openaiError}
            masked={settings?.settings?.openai_api_key?.masked}
            checking={isSaving && openaiKey.trim().length > 0}
          />
          <KeyField
            name="Gemini"
            prefix="or "
            href="https://aistudio.google.com/apikey"
            placeholder="AIza..."
            value={geminiKey}
            onChange={setGeminiKey}
            configured={geminiConfigured}
            valid={geminiValid}
            error={geminiError}
            masked={settings?.settings?.gemini_api_key?.masked}
            checking={isSaving && geminiKey.trim().length > 0}
          />
        </div>

        <div className="flex flex-col gap-1">
          {(hasKeyInput || !requiredConfigured) && (
            <button
              type="button"
              onClick={handleSaveKeys}
              disabled={isSaving || !hasKeyInput}
              className={ENTRY_BUTTON}
            >
              {isSaving ? 'checking…' : enteredKeyCount > 1 ? 'save keys' : 'save key'}
            </button>
          )}
          {requiredConfigured && (
            <button
              type="button"
              onClick={handleContinue}
              className={hasKeyInput ? ENTRY_BUTTON_QUIET : ENTRY_BUTTON}
            >
              continue
            </button>
          )}
        </div>
        <button type="button" onClick={onBack} className={`${ENTRY_LINK} self-start`}>
          back
        </button>
      </div>
    </>
  );
}

/** Which keys are still missing, said as a headline and what to do about it. */
function keysCopy(ready: { llm: boolean; embeddings: boolean; bedrock: boolean }) {
  if (ready.bedrock) {
    return {
      heading: 'no keys needed.',
      lead: 'Models run through Amazon Bedrock with the credentials this server already has. You can still add your own keys.',
    };
  }
  if (ready.llm && ready.embeddings) {
    return {
      heading: 'your keys are in.',
      lead: 'Sibyl can read what you save and find it again.',
    };
  }
  if (ready.llm) {
    return {
      heading: 'one key to go.',
      lead: 'Now OpenAI or Gemini, so Sibyl can find it all again.',
    };
  }
  if (ready.embeddings) {
    return {
      heading: 'one key to go.',
      lead: 'Now Anthropic, so Sibyl can understand what you save.',
    };
  }
  return {
    heading: 'two keys to go.',
    lead: 'Anthropic, so Sibyl understands what you save. OpenAI or Gemini, so it can find it again. Keys are encrypted on this server.',
  };
}

function KeyField({
  name,
  prefix,
  href,
  placeholder,
  value,
  onChange,
  configured,
  valid,
  error,
  masked,
  checking,
}: {
  name: string;
  /** Joins it to the field beside it. */
  prefix?: string;
  /** Where to get one. */
  href: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  configured: boolean;
  valid: boolean | null | undefined;
  error: string | null | undefined;
  masked: string | null | undefined;
  checking: boolean;
}) {
  const [shown, setShown] = useState(false);
  const inputId = `api-key-${name.toLowerCase()}`;
  const rejected = !checking && valid === false && (configured || value.trim() !== '');

  return (
    <div>
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <span className="text-lg font-semibold font-wide">
          {prefix}
          <label htmlFor={inputId}>{name}</label>
        </span>
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Get a key from ${name}`}
          className="text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
        >
          get a key
        </a>
      </div>
      <div className="relative">
        <Input
          id={inputId}
          type={shown ? 'text' : 'password'}
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={event => onChange(event.target.value)}
          placeholder={configured && masked ? masked : placeholder}
          aria-label={`${name} API key`}
          aria-describedby={`${inputId}-status`}
          aria-invalid={rejected || undefined}
          className="h-15 pl-5 pr-20 font-mono"
        />
        {value && (
          <button
            type="button"
            onClick={() => setShown(!shown)}
            aria-label={shown ? `Hide ${name} API key` : `Show ${name} API key`}
            className="absolute inset-y-0 right-0 min-w-16 px-4 font-semibold text-sc-fg-muted hover:text-sc-fg-primary"
          >
            {shown ? 'hide' : 'show'}
          </button>
        )}
      </div>
      <p
        id={`${inputId}-status`}
        aria-live="polite"
        className={`font-semibold not-empty:mt-2 ${
          checking ? 'text-sc-fg-muted' : rejected ? 'text-sc-red' : 'text-sc-green'
        }`}
      >
        {checking
          ? 'checking…'
          : rejected
            ? error || "This key didn't work."
            : configured
              ? 'saved'
              : ''}
      </p>
    </div>
  );
}
