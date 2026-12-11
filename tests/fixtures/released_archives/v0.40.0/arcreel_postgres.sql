--
-- PostgreSQL database dump
--


-- Dumped from database version 16.15 (Debian 16.15-1.pgdg13+2)
-- Dumped by pg_dump version 16.15 (Debian 16.15-1.pgdg13+2)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: agent_anthropic_credentials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_anthropic_credentials (
    id integer NOT NULL,
    user_id character varying(64) DEFAULT 'default'::character varying NOT NULL,
    preset_id character varying(64) NOT NULL,
    display_name character varying(128) NOT NULL,
    base_url text NOT NULL,
    api_key text NOT NULL,
    model character varying(128),
    haiku_model character varying(128),
    sonnet_model character varying(128),
    opus_model character varying(128),
    subagent_model character varying(128),
    is_active boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    multiplier double precision DEFAULT 1 NOT NULL,
    tier_bindings json
);


--
-- Name: agent_anthropic_credentials_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_anthropic_credentials_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: agent_anthropic_credentials_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_anthropic_credentials_id_seq OWNED BY public.agent_anthropic_credentials.id;


--
-- Name: agent_session_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_session_entries (
    project_key character varying NOT NULL,
    session_id character varying NOT NULL,
    subpath character varying DEFAULT ''::character varying NOT NULL,
    seq bigint NOT NULL,
    uuid character varying,
    entry_type character varying NOT NULL,
    payload json NOT NULL,
    mtime_ms bigint NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: agent_session_event_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_session_event_log (
    session_id character varying NOT NULL,
    seq bigint NOT NULL,
    entry_type character varying NOT NULL,
    payload json NOT NULL,
    client_key character varying,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: agent_session_summaries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_session_summaries (
    project_key character varying NOT NULL,
    session_id character varying NOT NULL,
    mtime_ms bigint NOT NULL,
    data json NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: agent_session_user_message_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_session_user_message_links (
    session_id character varying NOT NULL,
    user_entry_uuid character varying NOT NULL,
    sdk_entry_uuid character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: agent_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_sessions (
    id character varying NOT NULL,
    sdk_session_id character varying NOT NULL,
    project_name character varying NOT NULL,
    title character varying DEFAULT ''::character varying NOT NULL,
    status character varying DEFAULT 'idle'::character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL,
    superseded_by character varying,
    fork_parent_session_id character varying,
    fork_anchor_uuid character varying,
    credential_id integer,
    model character varying(128),
    reasoning_effort character varying(32),
    context_usage_json text
);


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: api_calls; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_calls (
    id integer NOT NULL,
    project_name character varying NOT NULL,
    call_type character varying NOT NULL,
    model character varying NOT NULL,
    prompt text,
    resolution character varying,
    duration_seconds integer,
    aspect_ratio character varying,
    generate_audio boolean,
    status character varying DEFAULT 'pending'::character varying NOT NULL,
    error_message text,
    output_path text,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone,
    duration_ms bigint,
    retry_count integer DEFAULT 0 NOT NULL,
    cost_amount double precision DEFAULT '0'::double precision,
    created_at timestamp with time zone NOT NULL,
    currency character varying DEFAULT 'USD'::character varying NOT NULL,
    provider character varying DEFAULT 'gemini'::character varying NOT NULL,
    usage_tokens integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL,
    input_tokens integer,
    output_tokens integer,
    segment_id character varying,
    image_input_tokens integer,
    image_output_tokens integer,
    text_input_tokens integer,
    text_output_tokens integer,
    last_provider_response json,
    task_id character varying,
    purpose character varying,
    session_id character varying,
    inputs json,
    error_code character varying,
    error_params json,
    unpriced_reason character varying,
    cache_read_tokens integer,
    cache_write_5m_tokens integer,
    cache_write_1h_tokens integer
);


--
-- Name: api_calls_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.api_calls_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: api_calls_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.api_calls_id_seq OWNED BY public.api_calls.id;


--
-- Name: api_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_keys (
    id integer NOT NULL,
    name character varying NOT NULL,
    key_hash character varying NOT NULL,
    key_prefix character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone,
    last_used_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: api_keys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.api_keys_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: api_keys_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.api_keys_id_seq OWNED BY public.api_keys.id;


--
-- Name: asset_derivatives; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.asset_derivatives (
    id character varying(36) NOT NULL,
    asset_id character varying(36) NOT NULL,
    name character varying(200) NOT NULL,
    description text NOT NULL,
    image_path character varying(500),
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    image_digest character varying(64),
    image_content_id character varying(64),
    image_storage json
);


--
-- Name: asset_library_account; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.asset_library_account (
    id integer NOT NULL,
    site character varying(16) NOT NULL,
    name character varying(128) NOT NULL,
    region character varying(64) NOT NULL,
    project_name character varying(128) NOT NULL,
    access_key_id text NOT NULL,
    secret_access_key text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: asset_library_account_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.asset_library_account_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: asset_library_account_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.asset_library_account_id_seq OWNED BY public.asset_library_account.id;


--
-- Name: asset_library_binding; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.asset_library_binding (
    id integer NOT NULL,
    account_id integer NOT NULL,
    credential_type character varying(16) NOT NULL,
    credential_id integer NOT NULL,
    confirmed_fingerprint character varying(64) NOT NULL,
    confirmed_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: asset_library_binding_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.asset_library_binding_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: asset_library_binding_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.asset_library_binding_id_seq OWNED BY public.asset_library_binding.id;


--
-- Name: assets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assets (
    id character varying(36) NOT NULL,
    type character varying(32) NOT NULL,
    name character varying(200) NOT NULL,
    description text NOT NULL,
    voice_style text NOT NULL,
    image_path character varying(500),
    source_project character varying(200),
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    audio_path character varying(500),
    image_digest character varying(64),
    image_content_id character varying(64),
    image_storage json
);


--
-- Name: batch_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.batch_tasks (
    batch_id character varying NOT NULL,
    task_id character varying NOT NULL,
    unit_id character varying NOT NULL,
    deduped boolean NOT NULL
);


--
-- Name: batches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.batches (
    batch_id character varying NOT NULL,
    project_name character varying NOT NULL,
    operation character varying NOT NULL,
    requested_json text NOT NULL,
    blocked_json text NOT NULL,
    source character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL
);


--
-- Name: builtin_provider_model; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.builtin_provider_model (
    id integer NOT NULL,
    provider_id character varying(64) NOT NULL,
    model_id character varying(128) NOT NULL,
    enabled boolean NOT NULL,
    user_added boolean NOT NULL,
    media_type character varying(16),
    multiplier double precision DEFAULT 1 NOT NULL,
    entry_binding character varying(255),
    capability_overrides json,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    endpoint character varying(64),
    image_input_mode character varying(16)
);


--
-- Name: builtin_provider_model_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.builtin_provider_model_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: builtin_provider_model_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.builtin_provider_model_id_seq OWNED BY public.builtin_provider_model.id;


--
-- Name: catalog_official_sync; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.catalog_official_sync (
    id integer NOT NULL,
    dataset_version character varying(32),
    catalog bytea,
    last_success_at timestamp with time zone,
    last_error text,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: catalog_user_entry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.catalog_user_entry (
    id integer NOT NULL,
    maker character varying(128) NOT NULL,
    name character varying(255) NOT NULL,
    media_type character varying(16) NOT NULL,
    entry json NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    user_created boolean DEFAULT false NOT NULL
);


--
-- Name: catalog_user_entry_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.catalog_user_entry_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: catalog_user_entry_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.catalog_user_entry_id_seq OWNED BY public.catalog_user_entry.id;


--
-- Name: custom_endpoint; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.custom_endpoint (
    id integer NOT NULL,
    definition json NOT NULL,
    kind character varying(32) NOT NULL,
    schema_version character varying(32) NOT NULL,
    media_type character varying(16) NOT NULL,
    display_name character varying(128) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: custom_endpoint_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.custom_endpoint_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: custom_endpoint_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.custom_endpoint_id_seq OWNED BY public.custom_endpoint.id;


--
-- Name: custom_provider; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.custom_provider (
    id integer NOT NULL,
    display_name character varying(128) NOT NULL,
    base_url text NOT NULL,
    api_key text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    discovery_format character varying(32) NOT NULL,
    image_max_workers integer,
    video_max_workers integer,
    audio_max_workers integer,
    CONSTRAINT ck_custom_provider_audio_max_workers_positive CHECK (((audio_max_workers IS NULL) OR (audio_max_workers >= 1))),
    CONSTRAINT ck_custom_provider_image_max_workers_positive CHECK (((image_max_workers IS NULL) OR (image_max_workers >= 1))),
    CONSTRAINT ck_custom_provider_video_max_workers_positive CHECK (((video_max_workers IS NULL) OR (video_max_workers >= 1)))
);


--
-- Name: custom_provider_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.custom_provider_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: custom_provider_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.custom_provider_id_seq OWNED BY public.custom_provider.id;


--
-- Name: custom_provider_model; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.custom_provider_model (
    id integer NOT NULL,
    provider_id integer NOT NULL,
    model_id character varying(128) NOT NULL,
    display_name character varying(128) NOT NULL,
    is_default boolean NOT NULL,
    is_enabled boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    resolution character varying(64),
    endpoint character varying(32) NOT NULL,
    capability_overrides json,
    path_overrides json,
    multiplier double precision DEFAULT 1 NOT NULL,
    entry_binding character varying(255),
    image_input_mode character varying(16)
);


--
-- Name: custom_provider_model_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.custom_provider_model_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: custom_provider_model_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.custom_provider_model_id_seq OWNED BY public.custom_provider_model.id;


--
-- Name: external_image_lease; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.external_image_lease (
    id integer NOT NULL,
    lease_id character varying(64) NOT NULL,
    holder_kind character varying(16) NOT NULL,
    holder_id character varying(128) NOT NULL,
    holder_key character varying(160) NOT NULL,
    purpose character varying(32) NOT NULL,
    mode character varying(16) NOT NULL,
    content_version_id character varying(64),
    content_digest character varying(64) NOT NULL,
    file_ext character varying(16) NOT NULL,
    content_type character varying(64) NOT NULL,
    size_bytes integer NOT NULL,
    connection_id integer,
    bucket character varying(255),
    object_key text,
    relay_object_id integer,
    local_relpath character varying(128),
    token_sha256 character varying(64),
    state character varying(16) NOT NULL,
    signed_at timestamp with time zone,
    expires_at timestamp with time zone,
    outcome character varying(16),
    outcome_at timestamp with time zone,
    cleanup_attempts integer NOT NULL,
    next_attempt_at timestamp with time zone,
    last_error character varying(128),
    cleaned_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: external_image_lease_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.external_image_lease_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: external_image_lease_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.external_image_lease_id_seq OWNED BY public.external_image_lease.id;


--
-- Name: market_installation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.market_installation (
    custom_endpoint_id integer NOT NULL,
    source_key character varying(2048) NOT NULL,
    slug character varying(64) NOT NULL,
    installed_version text NOT NULL,
    installed_digest character varying(64) NOT NULL,
    installed_at timestamp with time zone NOT NULL
);


--
-- Name: market_source; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.market_source (
    id integer NOT NULL,
    kind character varying(16) NOT NULL,
    display_name character varying(128) NOT NULL,
    address character varying(2048) NOT NULL,
    index_url character varying(2048) NOT NULL,
    canonical_key character varying(2048) NOT NULL,
    is_enabled boolean NOT NULL,
    "position" integer NOT NULL,
    cached_index json,
    fetched_at timestamp with time zone,
    etag character varying(512),
    status character varying(32) NOT NULL,
    last_error text,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: market_source_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.market_source_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: market_source_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.market_source_id_seq OWNED BY public.market_source.id;


--
-- Name: market_submission; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.market_submission (
    custom_endpoint_id integer NOT NULL,
    token character varying(64) NOT NULL,
    type character varying(32) NOT NULL,
    slug character varying(64) NOT NULL,
    status character varying(16) NOT NULL,
    pr_url text NOT NULL,
    submitted_at timestamp with time zone NOT NULL
);


--
-- Name: object_storage_connection; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_storage_connection (
    id integer NOT NULL,
    kind character varying(16) NOT NULL,
    region character varying(64) NOT NULL,
    endpoint text NOT NULL,
    bucket character varying(255) NOT NULL,
    access_key_id text NOT NULL,
    secret_access_key text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    slot integer,
    addressing_style character varying(16) DEFAULT 'auto'::character varying NOT NULL,
    needs_endpoint_review boolean DEFAULT false NOT NULL,
    relocating boolean DEFAULT false NOT NULL,
    relocate_delete_remote boolean,
    relocate_mode character varying(16)
);


--
-- Name: object_storage_connection_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.object_storage_connection_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: object_storage_connection_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.object_storage_connection_id_seq OWNED BY public.object_storage_connection.id;


--
-- Name: object_storage_formal_object; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_storage_formal_object (
    id integer NOT NULL,
    connection_id integer NOT NULL,
    endpoint text NOT NULL,
    bucket character varying(255) NOT NULL,
    object_key text NOT NULL,
    content_digest character varying(64) NOT NULL,
    size integer NOT NULL,
    state character varying(16) NOT NULL,
    created_attempt character varying(32),
    delete_attempts integer NOT NULL,
    next_attempt_at timestamp with time zone,
    last_error character varying(128),
    deleted_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: object_storage_formal_object_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.object_storage_formal_object_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: object_storage_formal_object_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.object_storage_formal_object_id_seq OWNED BY public.object_storage_formal_object.id;


--
-- Name: object_storage_formal_object_ref; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_storage_formal_object_ref (
    id integer NOT NULL,
    object_id integer NOT NULL,
    project_name character varying(255) NOT NULL,
    content_version_id character varying(64),
    attempt_id character varying(32),
    state character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: object_storage_formal_object_ref_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.object_storage_formal_object_ref_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: object_storage_formal_object_ref_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.object_storage_formal_object_ref_id_seq OWNED BY public.object_storage_formal_object_ref.id;


--
-- Name: object_storage_relay_object; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_storage_relay_object (
    id integer NOT NULL,
    connection_id integer NOT NULL,
    endpoint text NOT NULL,
    bucket character varying(255) NOT NULL,
    object_key text NOT NULL,
    link_id integer,
    state character varying(16) NOT NULL,
    url_expires_at timestamp with time zone,
    delete_attempts integer NOT NULL,
    next_attempt_at timestamp with time zone,
    last_error character varying(128),
    deleted_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: object_storage_relay_object_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.object_storage_relay_object_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: object_storage_relay_object_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.object_storage_relay_object_id_seq OWNED BY public.object_storage_relay_object.id;


--
-- Name: provider_asset_link; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.provider_asset_link (
    id integer NOT NULL,
    project_name character varying(255) NOT NULL,
    content_version_id character varying(64) NOT NULL,
    content_digest character varying(64) NOT NULL,
    resource_type character varying(64) NOT NULL,
    resource_id text NOT NULL,
    version integer NOT NULL,
    locator_path text NOT NULL,
    origin character varying(16) NOT NULL,
    account_id integer NOT NULL,
    site character varying(16) NOT NULL,
    region character varying(64) NOT NULL,
    provider_project_name character varying(128) NOT NULL,
    state character varying(16) NOT NULL,
    provider_asset_id text,
    provider_group_id text,
    submit_name character varying(64) NOT NULL,
    error_code character varying(128),
    error_message text,
    check_error character varying(128),
    selected boolean NOT NULL,
    unlinked_at timestamp with time zone,
    submitted_at timestamp with time zone,
    settled_at timestamp with time zone,
    next_check_at timestamp with time zone,
    check_attempts integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    account_identity character varying(64) NOT NULL
);


--
-- Name: provider_asset_link_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.provider_asset_link_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: provider_asset_link_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.provider_asset_link_id_seq OWNED BY public.provider_asset_link.id;


--
-- Name: provider_config; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.provider_config (
    id integer NOT NULL,
    provider character varying(32) NOT NULL,
    key character varying(64) NOT NULL,
    value text NOT NULL,
    is_secret boolean NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: provider_config_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.provider_config_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: provider_config_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.provider_config_id_seq OWNED BY public.provider_config.id;


--
-- Name: provider_credential; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.provider_credential (
    id integer NOT NULL,
    provider character varying(32) NOT NULL,
    name character varying(128) NOT NULL,
    api_key text,
    credentials_path text,
    base_url text,
    is_active boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    access_key text,
    secret_key text
);


--
-- Name: provider_credential_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.provider_credential_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: provider_credential_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.provider_credential_id_seq OWNED BY public.provider_credential.id;


--
-- Name: system_setting; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.system_setting (
    id integer NOT NULL,
    key character varying(64) NOT NULL,
    value text NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: system_setting_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.system_setting_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: system_setting_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.system_setting_id_seq OWNED BY public.system_setting.id;


--
-- Name: tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tasks (
    task_id character varying NOT NULL,
    project_name character varying NOT NULL,
    task_type character varying NOT NULL,
    media_type character varying NOT NULL,
    resource_id character varying NOT NULL,
    script_file character varying,
    payload_json text,
    status character varying NOT NULL,
    result_json text,
    error_message text,
    source character varying DEFAULT 'webui'::character varying NOT NULL,
    dependency_task_id character varying,
    dependency_group character varying,
    dependency_index integer,
    queued_at timestamp with time zone NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    updated_at timestamp with time zone NOT NULL,
    user_id character varying DEFAULT 'default'::character varying NOT NULL,
    cancelled_by character varying,
    provider_id character varying,
    provider_job_id character varying,
    resource_type character varying,
    provider_endpoint character varying,
    submitted_base_url character varying,
    execution_checkpoint_json text,
    batch_id character varying
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id character varying NOT NULL,
    username character varying NOT NULL,
    role character varying DEFAULT 'user'::character varying NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: worker_lease; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.worker_lease (
    name character varying NOT NULL,
    owner_id character varying NOT NULL,
    lease_until double precision NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: agent_anthropic_credentials id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_anthropic_credentials ALTER COLUMN id SET DEFAULT nextval('public.agent_anthropic_credentials_id_seq'::regclass);


--
-- Name: api_calls id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_calls ALTER COLUMN id SET DEFAULT nextval('public.api_calls_id_seq'::regclass);


--
-- Name: api_keys id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys ALTER COLUMN id SET DEFAULT nextval('public.api_keys_id_seq'::regclass);


--
-- Name: asset_library_account id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_account ALTER COLUMN id SET DEFAULT nextval('public.asset_library_account_id_seq'::regclass);


--
-- Name: asset_library_binding id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_binding ALTER COLUMN id SET DEFAULT nextval('public.asset_library_binding_id_seq'::regclass);


--
-- Name: builtin_provider_model id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.builtin_provider_model ALTER COLUMN id SET DEFAULT nextval('public.builtin_provider_model_id_seq'::regclass);


--
-- Name: catalog_user_entry id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_user_entry ALTER COLUMN id SET DEFAULT nextval('public.catalog_user_entry_id_seq'::regclass);


--
-- Name: custom_endpoint id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_endpoint ALTER COLUMN id SET DEFAULT nextval('public.custom_endpoint_id_seq'::regclass);


--
-- Name: custom_provider id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider ALTER COLUMN id SET DEFAULT nextval('public.custom_provider_id_seq'::regclass);


--
-- Name: custom_provider_model id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider_model ALTER COLUMN id SET DEFAULT nextval('public.custom_provider_model_id_seq'::regclass);


--
-- Name: external_image_lease id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.external_image_lease ALTER COLUMN id SET DEFAULT nextval('public.external_image_lease_id_seq'::regclass);


--
-- Name: market_source id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_source ALTER COLUMN id SET DEFAULT nextval('public.market_source_id_seq'::regclass);


--
-- Name: object_storage_connection id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_connection ALTER COLUMN id SET DEFAULT nextval('public.object_storage_connection_id_seq'::regclass);


--
-- Name: object_storage_formal_object id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_formal_object ALTER COLUMN id SET DEFAULT nextval('public.object_storage_formal_object_id_seq'::regclass);


--
-- Name: object_storage_formal_object_ref id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_formal_object_ref ALTER COLUMN id SET DEFAULT nextval('public.object_storage_formal_object_ref_id_seq'::regclass);


--
-- Name: object_storage_relay_object id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_relay_object ALTER COLUMN id SET DEFAULT nextval('public.object_storage_relay_object_id_seq'::regclass);


--
-- Name: provider_asset_link id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_asset_link ALTER COLUMN id SET DEFAULT nextval('public.provider_asset_link_id_seq'::regclass);


--
-- Name: provider_config id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_config ALTER COLUMN id SET DEFAULT nextval('public.provider_config_id_seq'::regclass);


--
-- Name: provider_credential id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_credential ALTER COLUMN id SET DEFAULT nextval('public.provider_credential_id_seq'::regclass);


--
-- Name: system_setting id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_setting ALTER COLUMN id SET DEFAULT nextval('public.system_setting_id_seq'::regclass);


--
-- Data for Name: agent_anthropic_credentials; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.agent_anthropic_credentials VALUES (1, 'default', 'anthropic', 'Fixture Primary Claude', 'https://anthropic.example.invalid', 'anth-fixture-token-0001', 'claude-sonnet-4-6', 'claude-haiku-4-5', 'claude-sonnet-4-6', 'claude-opus-4-6', NULL, true, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 1, '{"sonnet": "claude-sonnet-4-6"}');
INSERT INTO public.agent_anthropic_credentials VALUES (2, 'default', 'ark-coding-plan', 'Fixture Ark Coding Plan', 'https://ark.example.invalid/anthropic', 'anth-fixture-token-0002', 'doubao-seed-code', NULL, NULL, NULL, NULL, false, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 0.5, 'null');


--
-- Data for Name: agent_session_entries; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', '', 0, 'msg-bf-u1', 'user', '{"type": "user", "uuid": "msg-bf-u1", "parentUuid": null, "timestamp": "2026-12-01T12:00:00+00:00", "message": {"role": "user", "content": "Plan episode 1 harbor opening scene."}}', 1796739703117, '2026-12-08 14:21:43.117116+00', '2026-12-08 14:21:43.117116+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', '', 1, 'msg-bf-a1', 'assistant', '{"type": "assistant", "uuid": "msg-bf-a1", "parentUuid": "msg-bf-u1", "timestamp": "2026-12-01T12:00:00+00:00", "message": {"id": "resp-bf-1", "role": "assistant", "content": [{"type": "text", "text": "Delegating shot breakdown to helper agent."}, {"type": "tool_use", "id": "toolu_sub_01", "name": "Agent", "input": {"description": "Outline harbor opening shots"}}]}}', 1796739703117, '2026-12-08 14:21:43.117116+00', '2026-12-08 14:21:43.117116+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', '', 2, 'msg-bf-u2', 'user', '{"type": "user", "uuid": "msg-bf-u2", "parentUuid": "msg-bf-a1", "timestamp": "2026-12-01T12:00:00+00:00", "toolUseResult": {"agentId": "sub-1"}, "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_sub_01", "content": "Prepared 1 opening shot at the harbor pier."}]}}', 1796739703117, '2026-12-08 14:21:43.117116+00', '2026-12-08 14:21:43.117116+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', '', 3, 'msg-bf-a2', 'assistant', '{"type": "assistant", "uuid": "msg-bf-a2", "parentUuid": "msg-bf-u2", "timestamp": "2026-12-01T12:00:00+00:00", "message": {"id": "resp-bf-2", "role": "assistant", "content": [{"type": "text", "text": "Episode 1 harbor opening plan is complete."}]}}', 1796739703117, '2026-12-08 14:21:43.117116+00', '2026-12-08 14:21:43.117116+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', 'subagents/agent-sub-1', 0, 'msg-sub-u1', 'user', '{"type": "user", "uuid": "msg-sub-u1", "parentUuid": null, "isSidechain": true, "agentId": "sub-1", "timestamp": "2026-12-01T12:00:00+00:00", "message": {"role": "user", "content": "Draft opening harbor shot details."}}', 1796739703153, '2026-12-08 14:21:43.153567+00', '2026-12-08 14:21:43.153567+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', 'subagents/agent-sub-1', 1, 'msg-sub-a1', 'assistant', '{"type": "assistant", "uuid": "msg-sub-a1", "parentUuid": "msg-sub-u1", "isSidechain": true, "agentId": "sub-1", "timestamp": "2026-12-01T12:00:00+00:00", "message": {"id": "resp-sub-1", "role": "assistant", "content": [{"type": "text", "text": "Shot E1S1: Lin stands by the dawn harbor pier."}]}}', 1796739703153, '2026-12-08 14:21:43.153567+00', '2026-12-08 14:21:43.153567+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-logged', '', 0, 'msg-logged-u1', 'user', '{"type": "user", "uuid": "msg-logged-u1", "parentUuid": null, "timestamp": "2026-12-01T12:00:00+00:00", "message": {"role": "user", "content": "Check episode 1 storyboard status."}}', 1796739703181, '2026-12-08 14:21:43.18192+00', '2026-12-08 14:21:43.18192+00', 'default');
INSERT INTO public.agent_session_entries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-logged', '', 1, 'msg-logged-a1', 'assistant', '{"type": "assistant", "uuid": "msg-logged-a1", "parentUuid": "msg-logged-u1", "timestamp": "2026-12-01T12:00:00+00:00", "message": {"id": "resp-logged-a1", "role": "assistant", "content": [{"type": "text", "text": "Episode 1 storyboard E1S1 is ready."}]}}', 1796739703181, '2026-12-08 14:21:43.18192+00', '2026-12-08 14:21:43.18192+00', 'default');


--
-- Data for Name: agent_session_event_log; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.agent_session_event_log VALUES ('sdk-v040-logged', 0, 'user', '{"type": "user", "content": [{"type": "text", "text": "Check episode 1 storyboard status."}], "uuid": "msg-logged-u1", "timestamp": "2026-12-01T12:00:00+00:00"}', NULL, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'default');
INSERT INTO public.agent_session_event_log VALUES ('sdk-v040-logged', 1, 'assistant', '{"type": "assistant", "content": [{"type": "text", "text": "Episode 1 storyboard E1S1 is ready."}], "message_id": "resp-logged-a1", "uuid": "msg-logged-a1", "timestamp": "2026-12-01T12:00:00+00:00"}', NULL, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'default');


--
-- Data for Name: agent_session_summaries; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.agent_session_summaries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-backfill', 1796739703117, '{"is_sidechain": false, "created_at": 1796126400000, "first_prompt": "Plan episode 1 harbor opening scene.", "first_prompt_locked": true}', '2026-12-08 14:21:43.117116+00', '2026-12-08 14:21:43.117116+00', 'default');
INSERT INTO public.agent_session_summaries VALUES ('-arcreel-fixtures-golden-v040', 'sdk-v040-logged', 1796739703181, '{"is_sidechain": false, "created_at": 1796126400000, "first_prompt": "Check episode 1 storyboard status.", "first_prompt_locked": true}', '2026-12-08 14:21:43.18192+00', '2026-12-08 14:21:43.18192+00', 'default');


--
-- Data for Name: agent_session_user_message_links; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: agent_sessions; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.agent_sessions VALUES ('sess-v040-backfill', 'sdk-v040-backfill', 'golden-v040', '', 'idle', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'default', NULL, NULL, NULL, 1, 'claude-sonnet-4-6', 'medium', '{"input_tokens": 1200, "output_tokens": 340}');
INSERT INTO public.agent_sessions VALUES ('sess-v040-logged', 'sdk-v040-logged', 'golden-v040', 'Existing Logged Session', 'idle', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'default', NULL, NULL, NULL, 2, 'doubao-seed-code', NULL, NULL);


--
-- Data for Name: alembic_version; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.alembic_version VALUES ('e9a1c3f4d812');


--
-- Data for Name: api_calls; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.api_calls VALUES (1, 'golden-v040', 'text', 'claude-sonnet-4-6', 'Plan episode 1 harbor opening scene.', NULL, NULL, NULL, NULL, 'success', NULL, NULL, '2026-12-08 14:21:43.215719+00', '2026-12-08 14:21:43.215719+00', 0, 0, 0.0087, '2026-12-08 14:21:43.228684+00', 'USD', 'agent-1', 1540, '2026-12-08 14:21:43.228692+00', 'default', 1200, 340, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'assistant_session', 'sess-v040-backfill', NULL, NULL, NULL, NULL, 0, 0, 0);
INSERT INTO public.api_calls VALUES (2, 'golden-v040', 'text', 'claude-haiku-4-5', 'Draft opening harbor shot details.', NULL, NULL, NULL, NULL, 'success', NULL, NULL, '2026-12-08 14:21:43.243687+00', '2026-12-08 14:21:43.243687+00', 0, 0, 0.001, '2026-12-08 14:21:43.25303+00', 'USD', 'agent-5', 520, '2026-12-08 14:21:43.253037+00', 'default', 400, 120, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'assistant_session', 'sess-v040-backfill', NULL, NULL, NULL, NULL, 0, 0, 0);
INSERT INTO public.api_calls VALUES (3, 'golden-v040', 'image', 'doubao-seedream-5.5', 'Wide shot of Lin standing on the misty stone harbor pier at dawn', NULL, NULL, NULL, NULL, 'success', NULL, 'storyboards/scene_E1S1.png', '2026-12-08 14:21:43.265653+00', '2026-12-08 14:21:43.303441+00', 37, 0, 0, '2026-12-08 14:21:43.276919+00', 'CNY', 'ark-agent-plan', NULL, '2026-12-08 14:21:43.314027+00', 'default', NULL, NULL, 'E1S1', NULL, NULL, NULL, NULL, NULL, 'task-v040-001', NULL, NULL, 'null', NULL, 'null', NULL, NULL, NULL, NULL);
INSERT INTO public.api_calls VALUES (4, 'golden-v040', 'image', 'gemini-3.1-flash-image', 'Medium shot of Chen lifting a lantern at the harbor pier', NULL, NULL, NULL, NULL, 'success', NULL, 'storyboards/scene_E2S1.png', '2026-12-08 14:21:43.327949+00', '2026-12-08 14:21:43.366978+00', 39, 0, 0.067, '2026-12-08 14:21:43.336497+00', 'USD', 'gemini-aistudio', NULL, '2026-12-08 14:21:43.372399+00', 'default', NULL, NULL, 'E2S1', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'null', NULL, 'null', NULL, NULL, NULL, NULL);


--
-- Data for Name: api_keys; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: asset_derivatives; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: asset_library_account; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.asset_library_account VALUES (1, 'cn', 'Fixture Library Account', 'cn-beijing', 'default', 'ak-fixture-0001', 'sk-fixture-0001', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00');


--
-- Data for Name: asset_library_binding; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.asset_library_binding VALUES (1, 1, 'builtin', 7, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00');


--
-- Data for Name: assets; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: batch_tasks; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.batch_tasks VALUES ('batch-v040-001', 'task-v040-001', 'E1S1', false);


--
-- Data for Name: batches; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.batches VALUES ('batch-v040-001', 'golden-v040', 'generate_storyboard', '["E1S1"]', '[]', 'webui', '2026-12-01 12:00:00+00', 'default');


--
-- Data for Name: builtin_provider_model; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.builtin_provider_model VALUES (1, 'agnes', 'agnes-2.0-flash', false, false, NULL, 1, NULL, NULL, '2026-12-08 14:21:42.529542+00', '2026-12-08 14:21:42.529542+00', NULL, NULL);
INSERT INTO public.builtin_provider_model VALUES (2, 'agnes', 'agnes-image-2.1-flash', false, false, NULL, 1, NULL, NULL, '2026-12-08 14:21:42.529542+00', '2026-12-08 14:21:42.529542+00', NULL, NULL);
INSERT INTO public.builtin_provider_model VALUES (3, 'agnes', 'agnes-video-v2.0', false, false, NULL, 1, NULL, NULL, '2026-12-08 14:21:42.529542+00', '2026-12-08 14:21:42.529542+00', NULL, NULL);


--
-- Data for Name: catalog_official_sync; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: catalog_user_entry; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: custom_endpoint; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: custom_provider; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.custom_provider VALUES (1, 'Fixture OpenAI Relay', 'https://relay.example.invalid/v1', 'relay-fixture-token-0001', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'openai', 2, NULL, NULL);


--
-- Data for Name: custom_provider_model; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.custom_provider_model VALUES (1, 1, 'fixture-chat-v1', 'Fixture Chat v1', true, true, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', NULL, 'text', NULL, NULL, 1, NULL, NULL);


--
-- Data for Name: external_image_lease; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: market_installation; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: market_source; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: market_submission; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: object_storage_connection; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: object_storage_formal_object; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: object_storage_formal_object_ref; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: object_storage_relay_object; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: provider_asset_link; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: provider_config; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Data for Name: provider_credential; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.provider_credential VALUES (1, 'ark-agent-plan', 'Fixture Ark Agent Plan', 'ark-fixture-plan-token-0001', NULL, NULL, true, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', NULL, NULL);
INSERT INTO public.provider_credential VALUES (2, 'gemini-aistudio', 'Fixture Gemini Metered', 'gm-fixture-metered-token-0002', NULL, NULL, true, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', NULL, NULL);
INSERT INTO public.provider_credential VALUES (3, 'ark', 'Fixture Ark Metered', 'vk-fixture-metered-token-0003', NULL, NULL, true, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', NULL, NULL);


--
-- Data for Name: system_setting; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.system_setting VALUES (1, 'pre_upgrade_db_revision', '{"revision": null}', '2026-12-08 14:21:41.384133+00');
INSERT INTO public.system_setting VALUES (2, 'agent_default_credential_id', '1', '2026-12-01 12:00:00+00');


--
-- Data for Name: tasks; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.tasks VALUES ('task-v040-001', 'golden-v040', 'storyboard', 'image', 'E1S1', 'scripts/episode_1.json', '{"unit_id": "E1S1"}', 'completed', '{"output_path": "storyboards/scene_E1S1.png"}', NULL, 'webui', NULL, NULL, NULL, '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', '2026-12-01 12:00:00+00', 'default', NULL, 'ark-agent-plan', NULL, 'storyboards', 't2i', NULL, NULL, 'batch-v040-001');


--
-- Data for Name: users; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.users VALUES ('default', 'admin', 'admin', true, '2026-12-08 14:21:41.440314+00', '2026-12-08 14:21:41.440314+00');


--
-- Data for Name: worker_lease; Type: TABLE DATA; Schema: public; Owner: -
--



--
-- Name: agent_anthropic_credentials_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.agent_anthropic_credentials_id_seq', 3, true);


--
-- Name: api_calls_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.api_calls_id_seq', 4, true);


--
-- Name: api_keys_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.api_keys_id_seq', 1, false);


--
-- Name: asset_library_account_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.asset_library_account_id_seq', 1, true);


--
-- Name: asset_library_binding_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.asset_library_binding_id_seq', 1, true);


--
-- Name: builtin_provider_model_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.builtin_provider_model_id_seq', 3, true);


--
-- Name: catalog_user_entry_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.catalog_user_entry_id_seq', 1, false);


--
-- Name: custom_endpoint_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.custom_endpoint_id_seq', 1, false);


--
-- Name: custom_provider_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.custom_provider_id_seq', 1, true);


--
-- Name: custom_provider_model_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.custom_provider_model_id_seq', 1, true);


--
-- Name: external_image_lease_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.external_image_lease_id_seq', 1, false);


--
-- Name: market_source_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.market_source_id_seq', 1, false);


--
-- Name: object_storage_connection_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.object_storage_connection_id_seq', 1, false);


--
-- Name: object_storage_formal_object_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.object_storage_formal_object_id_seq', 1, false);


--
-- Name: object_storage_formal_object_ref_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.object_storage_formal_object_ref_id_seq', 1, false);


--
-- Name: object_storage_relay_object_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.object_storage_relay_object_id_seq', 1, false);


--
-- Name: provider_asset_link_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.provider_asset_link_id_seq', 1, false);


--
-- Name: provider_config_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.provider_config_id_seq', 1, false);


--
-- Name: provider_credential_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.provider_credential_id_seq', 7, true);


--
-- Name: system_setting_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.system_setting_id_seq', 2, true);


--
-- Name: agent_anthropic_credentials agent_anthropic_credentials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_anthropic_credentials
    ADD CONSTRAINT agent_anthropic_credentials_pkey PRIMARY KEY (id);


--
-- Name: agent_session_entries agent_session_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_entries
    ADD CONSTRAINT agent_session_entries_pkey PRIMARY KEY (project_key, session_id, subpath, seq);


--
-- Name: agent_session_event_log agent_session_event_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_event_log
    ADD CONSTRAINT agent_session_event_log_pkey PRIMARY KEY (session_id, seq);


--
-- Name: agent_session_summaries agent_session_summaries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_summaries
    ADD CONSTRAINT agent_session_summaries_pkey PRIMARY KEY (project_key, session_id);


--
-- Name: agent_session_user_message_links agent_session_user_message_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_user_message_links
    ADD CONSTRAINT agent_session_user_message_links_pkey PRIMARY KEY (session_id, user_entry_uuid);


--
-- Name: agent_sessions agent_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_sessions
    ADD CONSTRAINT agent_sessions_pkey PRIMARY KEY (id);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: api_calls api_calls_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_calls
    ADD CONSTRAINT api_calls_pkey PRIMARY KEY (id);


--
-- Name: api_keys api_keys_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_key_hash_key UNIQUE (key_hash);


--
-- Name: api_keys api_keys_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_name_key UNIQUE (name);


--
-- Name: api_keys api_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_pkey PRIMARY KEY (id);


--
-- Name: asset_derivatives asset_derivatives_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_derivatives
    ADD CONSTRAINT asset_derivatives_pkey PRIMARY KEY (id);


--
-- Name: asset_library_account asset_library_account_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_account
    ADD CONSTRAINT asset_library_account_pkey PRIMARY KEY (id);


--
-- Name: asset_library_binding asset_library_binding_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_binding
    ADD CONSTRAINT asset_library_binding_pkey PRIMARY KEY (id);


--
-- Name: assets assets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assets
    ADD CONSTRAINT assets_pkey PRIMARY KEY (id);


--
-- Name: batch_tasks batch_tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batch_tasks
    ADD CONSTRAINT batch_tasks_pkey PRIMARY KEY (batch_id, task_id, unit_id);


--
-- Name: batches batches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batches
    ADD CONSTRAINT batches_pkey PRIMARY KEY (batch_id);


--
-- Name: builtin_provider_model builtin_provider_model_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.builtin_provider_model
    ADD CONSTRAINT builtin_provider_model_pkey PRIMARY KEY (id);


--
-- Name: catalog_official_sync catalog_official_sync_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_official_sync
    ADD CONSTRAINT catalog_official_sync_pkey PRIMARY KEY (id);


--
-- Name: catalog_user_entry catalog_user_entry_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_user_entry
    ADD CONSTRAINT catalog_user_entry_pkey PRIMARY KEY (id);


--
-- Name: custom_endpoint custom_endpoint_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_endpoint
    ADD CONSTRAINT custom_endpoint_pkey PRIMARY KEY (id);


--
-- Name: custom_provider_model custom_provider_model_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider_model
    ADD CONSTRAINT custom_provider_model_pkey PRIMARY KEY (id);


--
-- Name: custom_provider custom_provider_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider
    ADD CONSTRAINT custom_provider_pkey PRIMARY KEY (id);


--
-- Name: external_image_lease external_image_lease_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.external_image_lease
    ADD CONSTRAINT external_image_lease_pkey PRIMARY KEY (id);


--
-- Name: market_installation market_installation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_installation
    ADD CONSTRAINT market_installation_pkey PRIMARY KEY (custom_endpoint_id);


--
-- Name: market_installation market_installation_source_key_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_installation
    ADD CONSTRAINT market_installation_source_key_slug_key UNIQUE (source_key, slug);


--
-- Name: market_source market_source_canonical_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_source
    ADD CONSTRAINT market_source_canonical_key_key UNIQUE (canonical_key);


--
-- Name: market_source market_source_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_source
    ADD CONSTRAINT market_source_pkey PRIMARY KEY (id);


--
-- Name: market_submission market_submission_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_submission
    ADD CONSTRAINT market_submission_pkey PRIMARY KEY (custom_endpoint_id);


--
-- Name: object_storage_connection object_storage_connection_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_connection
    ADD CONSTRAINT object_storage_connection_pkey PRIMARY KEY (id);


--
-- Name: object_storage_formal_object object_storage_formal_object_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_formal_object
    ADD CONSTRAINT object_storage_formal_object_pkey PRIMARY KEY (id);


--
-- Name: object_storage_formal_object_ref object_storage_formal_object_ref_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_formal_object_ref
    ADD CONSTRAINT object_storage_formal_object_ref_pkey PRIMARY KEY (id);


--
-- Name: object_storage_relay_object object_storage_relay_object_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_storage_relay_object
    ADD CONSTRAINT object_storage_relay_object_pkey PRIMARY KEY (id);


--
-- Name: provider_asset_link provider_asset_link_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_asset_link
    ADD CONSTRAINT provider_asset_link_pkey PRIMARY KEY (id);


--
-- Name: provider_config provider_config_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_config
    ADD CONSTRAINT provider_config_pkey PRIMARY KEY (id);


--
-- Name: provider_credential provider_credential_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_credential
    ADD CONSTRAINT provider_credential_pkey PRIMARY KEY (id);


--
-- Name: system_setting system_setting_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_setting
    ADD CONSTRAINT system_setting_key_key UNIQUE (key);


--
-- Name: system_setting system_setting_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_setting
    ADD CONSTRAINT system_setting_pkey PRIMARY KEY (id);


--
-- Name: tasks tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT tasks_pkey PRIMARY KEY (task_id);


--
-- Name: agent_sessions uq_agent_sessions_sdk_session_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_sessions
    ADD CONSTRAINT uq_agent_sessions_sdk_session_id UNIQUE (sdk_session_id);


--
-- Name: asset_derivatives uq_asset_derivative_asset_name; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_derivatives
    ADD CONSTRAINT uq_asset_derivative_asset_name UNIQUE (asset_id, name);


--
-- Name: asset_library_binding uq_asset_library_binding_credential; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_binding
    ADD CONSTRAINT uq_asset_library_binding_credential UNIQUE (credential_type, credential_id);


--
-- Name: assets uq_asset_type_name; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assets
    ADD CONSTRAINT uq_asset_type_name UNIQUE (type, name);


--
-- Name: batch_tasks uq_batch_tasks_batch_unit; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batch_tasks
    ADD CONSTRAINT uq_batch_tasks_batch_unit UNIQUE (batch_id, unit_id);


--
-- Name: builtin_provider_model uq_builtin_provider_model; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.builtin_provider_model
    ADD CONSTRAINT uq_builtin_provider_model UNIQUE (provider_id, model_id);


--
-- Name: catalog_user_entry uq_catalog_user_entry; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_user_entry
    ADD CONSTRAINT uq_catalog_user_entry UNIQUE (maker, name, media_type);


--
-- Name: custom_provider_model uq_custom_provider_model; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider_model
    ADD CONSTRAINT uq_custom_provider_model UNIQUE (provider_id, model_id);


--
-- Name: provider_config uq_provider_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.provider_config
    ADD CONSTRAINT uq_provider_key UNIQUE (provider, key);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: users users_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_username_key UNIQUE (username);


--
-- Name: worker_lease worker_lease_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.worker_lease
    ADD CONSTRAINT worker_lease_pkey PRIMARY KEY (name);


--
-- Name: idx_agent_entries_listing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_agent_entries_listing ON public.agent_session_entries USING btree (project_key, session_id, mtime_ms);


--
-- Name: idx_agent_sessions_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_agent_sessions_project ON public.agent_sessions USING btree (project_name, updated_at);


--
-- Name: idx_agent_sessions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_agent_sessions_status ON public.agent_sessions USING btree (status);


--
-- Name: idx_api_calls_call_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_api_calls_call_type ON public.api_calls USING btree (call_type);


--
-- Name: idx_api_calls_project_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_api_calls_project_name ON public.api_calls USING btree (project_name);


--
-- Name: idx_api_calls_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_api_calls_started_at ON public.api_calls USING btree (started_at);


--
-- Name: idx_api_calls_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_api_calls_status ON public.api_calls USING btree (status);


--
-- Name: idx_api_calls_task_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_api_calls_task_id ON public.api_calls USING btree (task_id);


--
-- Name: idx_tasks_dedupe_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_tasks_dedupe_active ON public.tasks USING btree (project_name, user_id, task_type, resource_id, COALESCE(script_file, ''::character varying), COALESCE(resource_type, ''::character varying)) WHERE ((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying])::text[]));


--
-- Name: idx_tasks_dependency_task_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tasks_dependency_task_id ON public.tasks USING btree (dependency_task_id);


--
-- Name: idx_tasks_project_updated_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tasks_project_updated_at ON public.tasks USING btree (project_name, updated_at);


--
-- Name: idx_tasks_status_provider_queued; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tasks_status_provider_queued ON public.tasks USING btree (status, provider_id, queued_at);


--
-- Name: idx_tasks_status_queued_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tasks_status_queued_at ON public.tasks USING btree (status, queued_at);


--
-- Name: ix_agent_credential_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_credential_user ON public.agent_anthropic_credentials USING btree (user_id);


--
-- Name: ix_agent_event_log_client_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_event_log_client_key ON public.agent_session_event_log USING btree (client_key) WHERE (client_key IS NOT NULL);


--
-- Name: ix_agent_session_entries_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_session_entries_user_id ON public.agent_session_entries USING btree (user_id);


--
-- Name: ix_agent_session_event_log_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_session_event_log_user_id ON public.agent_session_event_log USING btree (user_id);


--
-- Name: ix_agent_session_summaries_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_session_summaries_user_id ON public.agent_session_summaries USING btree (user_id);


--
-- Name: ix_agent_session_user_message_links_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_session_user_message_links_user_id ON public.agent_session_user_message_links USING btree (user_id);


--
-- Name: ix_agent_sessions_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_agent_sessions_user_id ON public.agent_sessions USING btree (user_id);


--
-- Name: ix_api_calls_segment_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_calls_segment_id ON public.api_calls USING btree (segment_id);


--
-- Name: ix_api_calls_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_calls_user_id ON public.api_calls USING btree (user_id);


--
-- Name: ix_api_keys_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_keys_user_id ON public.api_keys USING btree (user_id);


--
-- Name: ix_asset_derivative_asset_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_asset_derivative_asset_id ON public.asset_derivatives USING btree (asset_id);


--
-- Name: ix_asset_library_binding_account_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_asset_library_binding_account_id ON public.asset_library_binding USING btree (account_id);


--
-- Name: ix_asset_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_asset_name ON public.assets USING btree (name);


--
-- Name: ix_asset_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_asset_type ON public.assets USING btree (type);


--
-- Name: ix_batches_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_batches_user_id ON public.batches USING btree (user_id);


--
-- Name: ix_builtin_provider_model_provider_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_builtin_provider_model_provider_id ON public.builtin_provider_model USING btree (provider_id);


--
-- Name: ix_custom_provider_model_provider_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_custom_provider_model_provider_id ON public.custom_provider_model USING btree (provider_id);


--
-- Name: ix_external_image_lease_connection; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_external_image_lease_connection ON public.external_image_lease USING btree (connection_id, state);


--
-- Name: ix_external_image_lease_holder_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_external_image_lease_holder_key ON public.external_image_lease USING btree (holder_key);


--
-- Name: ix_external_image_lease_relay_object; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_external_image_lease_relay_object ON public.external_image_lease USING btree (relay_object_id);


--
-- Name: ix_external_image_lease_state_next; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_external_image_lease_state_next ON public.external_image_lease USING btree (state, next_attempt_at);


--
-- Name: ix_object_storage_formal_object_ref_attempt; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_storage_formal_object_ref_attempt ON public.object_storage_formal_object_ref USING btree (attempt_id);


--
-- Name: ix_object_storage_formal_object_ref_object; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_storage_formal_object_ref_object ON public.object_storage_formal_object_ref USING btree (object_id);


--
-- Name: ix_object_storage_formal_object_ref_version; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_storage_formal_object_ref_version ON public.object_storage_formal_object_ref USING btree (project_name, content_version_id);


--
-- Name: ix_object_storage_formal_object_state_next; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_storage_formal_object_state_next ON public.object_storage_formal_object USING btree (state, next_attempt_at);


--
-- Name: ix_object_storage_relay_object_state_next; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_storage_relay_object_state_next ON public.object_storage_relay_object USING btree (state, next_attempt_at);


--
-- Name: ix_provider_asset_link_content_version; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_provider_asset_link_content_version ON public.provider_asset_link USING btree (project_name, content_version_id);


--
-- Name: ix_provider_asset_link_next_check_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_provider_asset_link_next_check_at ON public.provider_asset_link USING btree (next_check_at);


--
-- Name: ix_provider_config_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_provider_config_provider ON public.provider_config USING btree (provider);


--
-- Name: ix_provider_credential_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_provider_credential_provider ON public.provider_credential USING btree (provider);


--
-- Name: ix_tasks_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_tasks_batch_id ON public.tasks USING btree (batch_id);


--
-- Name: ix_tasks_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_tasks_user_id ON public.tasks USING btree (user_id);


--
-- Name: uq_agent_credential_one_active_per_user; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_agent_credential_one_active_per_user ON public.agent_anthropic_credentials USING btree (user_id) WHERE is_active;


--
-- Name: uq_agent_entries_uuid; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_agent_entries_uuid ON public.agent_session_entries USING btree (project_key, session_id, subpath, uuid) WHERE (uuid IS NOT NULL);


--
-- Name: uq_agent_event_log_client_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_agent_event_log_client_key ON public.agent_session_event_log USING btree (session_id, client_key) WHERE (client_key IS NOT NULL);


--
-- Name: uq_external_image_lease_lease_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_external_image_lease_lease_id ON public.external_image_lease USING btree (lease_id);


--
-- Name: uq_object_storage_connection_slot; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_object_storage_connection_slot ON public.object_storage_connection USING btree (slot);


--
-- Name: uq_object_storage_formal_object_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_object_storage_formal_object_key ON public.object_storage_formal_object USING btree (connection_id, bucket, object_key);


--
-- Name: uq_provider_asset_link_selected; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_provider_asset_link_selected ON public.provider_asset_link USING btree (project_name, content_version_id, account_identity, site, region, provider_project_name) WHERE selected;


--
-- Name: uq_provider_credential_one_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_provider_credential_one_active ON public.provider_credential USING btree (provider) WHERE is_active;


--
-- Name: agent_session_entries agent_session_entries_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_entries
    ADD CONSTRAINT agent_session_entries_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: agent_session_event_log agent_session_event_log_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_event_log
    ADD CONSTRAINT agent_session_event_log_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: agent_session_summaries agent_session_summaries_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_summaries
    ADD CONSTRAINT agent_session_summaries_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: agent_session_user_message_links agent_session_user_message_links_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_session_user_message_links
    ADD CONSTRAINT agent_session_user_message_links_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: asset_library_binding asset_library_binding_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_library_binding
    ADD CONSTRAINT asset_library_binding_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.asset_library_account(id) ON DELETE CASCADE;


--
-- Name: batch_tasks batch_tasks_batch_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batch_tasks
    ADD CONSTRAINT batch_tasks_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES public.batches(batch_id) ON DELETE CASCADE;


--
-- Name: batch_tasks batch_tasks_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batch_tasks
    ADD CONSTRAINT batch_tasks_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.tasks(task_id);


--
-- Name: batches batches_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.batches
    ADD CONSTRAINT batches_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: agent_sessions fk_agent_sessions_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_sessions
    ADD CONSTRAINT fk_agent_sessions_user_id FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: api_calls fk_api_calls_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_calls
    ADD CONSTRAINT fk_api_calls_user_id FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: api_keys fk_api_keys_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT fk_api_keys_user_id FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: asset_derivatives fk_asset_derivative_asset_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_derivatives
    ADD CONSTRAINT fk_asset_derivative_asset_id FOREIGN KEY (asset_id) REFERENCES public.assets(id) ON DELETE CASCADE;


--
-- Name: custom_provider_model fk_custom_provider_model_provider_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custom_provider_model
    ADD CONSTRAINT fk_custom_provider_model_provider_id FOREIGN KEY (provider_id) REFERENCES public.custom_provider(id) ON DELETE CASCADE;


--
-- Name: tasks fk_tasks_batch_id_batches; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT fk_tasks_batch_id_batches FOREIGN KEY (batch_id) REFERENCES public.batches(batch_id);


--
-- Name: tasks fk_tasks_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT fk_tasks_user_id FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: market_installation market_installation_custom_endpoint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_installation
    ADD CONSTRAINT market_installation_custom_endpoint_id_fkey FOREIGN KEY (custom_endpoint_id) REFERENCES public.custom_endpoint(id) ON DELETE CASCADE;


--
-- Name: market_submission market_submission_custom_endpoint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_submission
    ADD CONSTRAINT market_submission_custom_endpoint_id_fkey FOREIGN KEY (custom_endpoint_id) REFERENCES public.custom_endpoint(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--
