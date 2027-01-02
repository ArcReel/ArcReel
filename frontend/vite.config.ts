import { statSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
    plugins: [react(), tailwindcss(), localeBundles()],
    resolve: {
        alias: { "@": path.resolve(import.meta.dirname, "src") },
        extensions: [".mjs", ".mts", ".ts", ".tsx", ".js", ".jsx", ".json"],
    },
    server: {
        host: "0.0.0.0",
        port: 5173,
        proxy: {
            "/api": {
                target: "http://127.0.0.1:1241",
                changeOrigin: true,
            },
            "/mcp": {
                target: "http://127.0.0.1:1241",
                changeOrigin: true,
            },
            "/agent-installation-guide.md": {
                target: "http://127.0.0.1:1241",
                changeOrigin: true,
            },
        },
    },
    build: {
        outDir: "dist",
        emptyOutDir: true,
        // Keep unicode-range font subsets lazy, including the smallest woff2 files.
        assetsInlineLimit: file => file.endsWith(".woff2") ? false : undefined,
        rolldownOptions: {
            preserveEntrySignatures: false,
            output: {
                format: "es",
                codeSplitting: {
                    inlineChunks: {
                        maxSize: 16 * 1024,
                    },
                    groups: [
                        {
                            name: "vendor-react",
                            test: /[\\/]node_modules[\\/](?:react|react-dom|scheduler|use-sync-external-store|wouter|zustand|i18next|react-i18next|i18next-browser-languagedetector|i18next-resources-to-backend|eventsource-parser)[\\/]/,
                            includeDependenciesRecursively: false,
                            priority: 40,
                        },
                        {
                            name: "vendor-ui",
                            test: /[\\/]node_modules[\\/](?:@base-ui[\\/]|@floating-ui[\\/]|lucide-react[\\/]|tabbable[\\/]|class-variance-authority[\\/]|clsx[\\/]|tailwind-merge[\\/]|cn[\\/])/,
                            includeDependenciesRecursively: false,
                            priority: 30,
                        },
                        {
                            name: "locale-keys",
                            test: /^\0virtual:locale-keys\//,
                            priority: 20,
                        },
                        {
                            name: "app-core",
                            test: /[\\/]src[\\/](?:api[\\/]|i18n[\\/]index\.ts$|utils[\\/](?:async\.ts$|sse-stream\.ts$|tasks[\\/]task-target\.ts$)|stores[\\/](?:(?:auth|app|tasks|projects|config-status|onboarding|endpoint-catalog|item-locations|assistant)-store\.ts$|projects[\\/])|components[\\/]studio[\\/]shared[\\/](?:TaskCenterPopover\.tsx$|CancelConfirmDialog\.tsx$|use-task-cancellation\.ts$)|components[\\/]ui[\\/](?:dialog|dropdown-menu|button|popover|tooltip|badge|input|label|select|tabs|separator|skeleton|scroll-area|card|switch|textarea|checkbox|alert-dialog|sheet)\.tsx$)/,
                            includeDependenciesRecursively: false,
                            priority: 15,
                        },
                    ],
                },
            },
        },
    },
});

// 译文源文件只包含类型导入和数据。生产构建按命名空间共用一份键名，
// 各语言仍按需加载，语言特有的复数形式单独保留。
function localeBundles(): Plugin {
    const prefix = "virtual:locale-keys/";
    const root = path.join(import.meta.dirname, "src/i18n");
    async function messages(file: string): Promise<Record<string, unknown>> {
        const url = pathToFileURL(file);
        url.search = String(statSync(file).mtimeMs);
        return (await import(url.href)).default;
    }

    return {
        name: "locale-bundles",
        apply: "build",
        resolveId(id) {
            if (id.startsWith(prefix)) return "\0" + id;
        },
        async load(id) {
            const shared = id.startsWith("\0" + prefix);
            const name = shared ? id.slice(prefix.length + 1) : /\/src\/i18n\/(?:zh|en|vi|ru)\/(\w+)\.ts$/.exec(id)?.[1];
            if (!name) return;
            const reference = path.join(root, "en", name + ".ts");
            this.addWatchFile(reference);
            const schema = await messages(reference);
            const keys = Object.keys(schema).sort();
            if (shared) {
                return `const keys = ${JSON.stringify(keys)};
                    export default function unpack(values, extra) {
                        for (let i = 0; i < keys.length; i++) extra[keys[i]] = values[i];
                        return extra;
                    }`;
            }
            const data = await messages(id);
            const values = keys.map((key) => {
                if (!Object.hasOwn(data, key)) throw new Error(`Missing ${key} in ${id}`);
                return data[key];
            });
            const extra = Object.fromEntries(Object.entries(data).filter(([key]) => !Object.hasOwn(schema, key)));
            return `import unpack from "${prefix}${name}";
                export default unpack(${JSON.stringify(values)}, ${JSON.stringify(extra)});`;
        },
    };
}
