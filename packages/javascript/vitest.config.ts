import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["upstream/test/migration*.test.ts"],
    fileParallelism: false
  }
});
