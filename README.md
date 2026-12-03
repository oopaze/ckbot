# ckbot

Bot que roda o ciclo de desenvolvimento a partir das **issues do GitHub**:

brainstorm (perguntas) → mocks e prints → spec → plano → execução → validação com prints → PR.

Toda a conversa e todos os gates ficam na própria issue. Cada pergunta vira um comentário; o bot
para e só anda quando chega a resposta de quem tem cargo no repositório.

> **Estado:** desenho. A spec está em
> [`docs/specs/2026-12-02-ckbot-design.md`](docs/specs/2026-12-02-ckbot-design.md); o código
> ainda não começou.

## Como funciona

- **Vigia:** `ckbot run` consulta as issues e PRs dos repositórios configurados (sem webhook).
- **Ativação por label:** o dono coloca a label `ckbot` numa issue (de qualquer autor) e o bot
  começa pela triagem. Label colocada por quem não é dono é removida.
- **Review por label:** `ckbot:review` numa PR roda a skill de revisão e posta os achados.
- **Cargos:** dono, dev e revisor. Comentário de quem não tem cargo é só contexto.
- **Modelos:** você pede em linguagem natural na issue ("usa o opus na spec"); um modelo
  orquestrador entende e troca, sempre dentro da lista configurada.
- **Dois motores:** [OpenCode](https://opencode.ai) (servidor local ou online) e
  [Claude Code](https://claude.com/claude-code) em modo headless (com assinatura ou chave de API).
- **Skills:** por padrão o fluxo do [dev-powers](https://github.com/oopaze/dev-powers); cada
  evento pode apontar para uma skill de outro plugin.
- **Prints:** Wasabi, ou commitados na própria branch da issue.

## Instalação (planejada)

```bash
ckbot setup     # OpenCode (local ou online), Claude, GitHub, plugins, skills e prints
ckbot doctor    # testa tudo
ckbot run       # vigia
```

Segredos (senha do OpenCode, token do Claude, token do GitHub) ficam no chaveiro do sistema,
nunca no arquivo de configuração.
