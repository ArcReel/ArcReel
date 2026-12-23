import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import "@/i18n";
import type { EndpointRequest } from "@/types";
import { RequestAddresses } from "./RequestAddresses";

const OPENAI_CHAT: EndpointRequest = {
  name: "chat",
  display_name_key: "cp_request_chat",
  default_path: "/chat/completions",
  placeholders: [],
  base_url_rule: "append_v1",
};

const ANTHROPIC_MESSAGES: EndpointRequest = {
  name: "messages",
  display_name_key: "cp_request_messages",
  default_path: "/v1/messages",
  placeholders: [],
  base_url_rule: "strip_messages",
};

const SEEDANCE_SUBMIT: EndpointRequest = {
  name: "submit",
  display_name_key: "cp_request_submit",
  default_path: "/contents/generations/tasks",
  placeholders: [],
  base_url_rule: "ensure_api_v3",
};

describe("RequestAddresses", () => {
  it("stays quiet for root base URLs and non-conflicting OpenAI /v1 defaults", () => {
    const { rerender } = render(
      <RequestAddresses
        requests={[ANTHROPIC_MESSAGES, SEEDANCE_SUBMIT]}
        baseUrl="https://api.example.com"
        modelId="demo"
        overrides={null}
        onChange={vi.fn()}
      />,
    );
    expect(screen.queryByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).not.toBeInTheDocument();

    rerender(
      <RequestAddresses
        requests={[OPENAI_CHAT]}
        baseUrl="https://api.example.com/v1"
        modelId="gpt-5.4"
        overrides={null}
        onChange={vi.fn()}
      />,
    );
    expect(screen.queryByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).not.toBeInTheDocument();
  });

  it("shows a version-prefix hint when /v1 collides with another path or when editing a path override", () => {
    const { rerender } = render(
      <RequestAddresses
        requests={[ANTHROPIC_MESSAGES]}
        baseUrl="https://api.example.com/v1"
        modelId="claude-sonnet-5.5"
        overrides={null}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).toBeInTheDocument();

    rerender(
      <RequestAddresses
        requests={[SEEDANCE_SUBMIT]}
        baseUrl="https://api.example.com/v1"
        modelId="doubao-seedance-2.5"
        overrides={null}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).toBeInTheDocument();

    rerender(
      <RequestAddresses
        requests={[OPENAI_CHAT]}
        baseUrl="https://api.example.com/v1"
        modelId="gpt-5.4"
        overrides={null}
        onChange={vi.fn()}
      />,
    );
    expect(screen.queryByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /\/chat\/completions/ }));
    expect(screen.getByText(/\/v1.*供应商接口地址中去掉|remove \/v1 from the provider base URL/i)).toBeInTheDocument();
  });
});
