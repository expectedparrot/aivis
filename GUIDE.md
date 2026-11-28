# Aivis workflow guide

Choose the brand, its competitors, and the question that frequent mentions would answer. Assemble representative user prompts before sampling. Fix the model set and repetitions so runs from different dates can be compared.

For a study of freelance hiring, start a local project and add a discovery prompt.

```bash
aivis init --brand Upwork --no-generate
aivis prompts add "how do I hire a freelance developer" --cluster category
```

Review the proposed model calls with `aivis run --dry-run`. After collection, keep the immutable responses and the version of the extraction method alongside the report. Inspect the underlying mentions for a few answers before interpreting a change in share of voice.

[Package setup and reference](README.md)
