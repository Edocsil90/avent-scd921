# Philips Avent SCD921 para Home Assistant

Integração (HACS) e bridge de vídeo para o intercomunicador **Philips Avent Connected Baby Monitor SCD921**. Mostra a câmara, a temperatura e os alertas no Home Assistant, e controla a luz noturna, as canções de embalar e o modo Privacidade, pela rede local sempre que possível.

*English: a Home Assistant integration (HACS) and an RTSP video bridge for the Philips Avent SCD921 baby monitor. The interface is available in English and Portuguese.*

> [!WARNING]
> Projeto não oficial, sem ligação à Philips nem à Tuya. **Não substitui a unidade dos pais nem a vigilância de um adulto.** Um alerta pode chegar tarde ou não chegar.

> [!NOTE]
> Versão 0.1.0. Foi testada com uma cloud, um broker MQTT e um intercomunicador **simulados**, e ainda não com um SCD921 real. Se tiver um, os relatos são bem-vindos.

## O que inclui

| Entidade | Para que serve | Data point |
|---|---|---|
| Câmara | Vídeo H.264 e áudio em direto; imagens para notificações | — |
| Temperatura ambiente | °C | 207 |
| Sinal Wi-Fi | dBm, lido da cloud ([limitações](#limitações)) | — |
| Luz noturna | Ligar, desligar e brilho | 138, 158 |
| Canções de embalar | Leitor multimédia: tocar, pausar, parar, faixas 1 a 15, volume | 201, 202, 209 |
| Modo Privacidade | Desliga a câmara | 237 |
| Deteção de som, deteção de movimento | Ligam os detetores do aparelho | 139, 134 |
| Som ou choro, movimento | Alertas, com tempo de espera configurável | 141, 250, 212 |

O modelo suportado é o **SCD921** (product id `kzm54lhabeeucq5a`). O SCD923 e o SCD973 partilham este id e podem funcionar, mas não são o objetivo do projeto; para eles existe o [aventproxy](https://github.com/thekoma/aventproxy).

## Como funciona

```
                    ┌──────────────── Home Assistant ────────────────┐
 SCD921 ◄─ TCP 6668 ┤ integração avent_scd921 ─► .avent_bridge_state.json
   │                └──────▲──────────────────────────────┬──────────┘
   │                       │ RTSP :38554                  │ fsnotify
   └── WebRTC (H.264) ──► avent-bridge ◄──────────────────┘
                           │
                           └─ MQTT/HTTPS ─ cloud (só para negociar a sessão)
```

- **Controlo:** os comandos vão diretamente ao aparelho (protocolo Tuya 3.3 ou 3.4, AES). Se falharem, seguem pela cloud.
- **Estado:** o aparelho envia as alterações pela rede local, e a cloud é consultada a cada 30 segundos. Sem internet, os controlos continuam a funcionar, mesmo que o Home Assistant reinicie.
- **Vídeo:** a sessão é negociada pela cloud, mas a imagem vem diretamente do aparelho quando estão na mesma rede. O registo da bridge diz `path=direct` ou `path=relay`. A câmara só transmite enquanto alguém está a ver.

## Instalação

Precisa do Home Assistant 2026.2 ou posterior, de Docker para a bridge, e da conta da aplicação Baby Monitor+.

### 1. Integração

1. No HACS, abra **⋮ → Repositórios personalizados**, adicione o endereço deste repositório com o tipo *Integração* e instale-a.
2. Reinicie o Home Assistant.
3. Em **Definições → Dispositivos e serviços → Adicionar integração**, escolha **Philips Avent SCD921**.

Sem o HACS, copie `custom_components/avent_scd921` para a pasta `custom_components` da configuração.

### 2. Bridge de vídeo

```bash
git clone https://github.com/Edocsil90/avent-scd921.git
cd avent-scd921
cp .env.example .env      # indique a pasta de configuração em HA_CONFIG
docker compose up -d --build
docker compose logs -f avent-bridge
```

A bridge espera pelo ficheiro `.avent_bridge_state.json`, que a integração cria, e deteta sozinha as alterações.

### Proxmox

**Home Assistant Container num LXC.** É o caso mais simples: corra a bridge no mesmo LXC, com `HA_CONFIG` a apontar para a pasta de configuração. O LXC precisa de `nesting=1` para o Docker. Para uma instalação de teste com tudo incluído: `docker compose --profile homeassistant up -d --build`.

**Home Assistant OS numa VM.** A bridge corre noutro LXC e lê a pasta de configuração por Samba:

1. Instale o add-on *Samba share* no Home Assistant.
2. No anfitrião Proxmox, monte a partilha (um LXC sem privilégios não o consegue fazer):
   ```bash
   mkdir -p /mnt/ha-config
   # /root/.ha-smb contém username=... e password=..., com permissões 600
   echo '//IP_DO_HA/config /mnt/ha-config cifs credentials=/root/.ha-smb,uid=100000,gid=100000,file_mode=0600,dir_mode=0700,ro,_netdev 0 0' >> /etc/fstab
   mount /mnt/ha-config
   pct set ID_DO_LXC -mp0 /mnt/ha-config,mp=/opt/homeassistant/config,ro=1
   ```
   O `uid=100000` é o root visto de um LXC sem privilégios; num LXC privilegiado use `uid=0,gid=0`.
3. Nas opções da integração, mude **Endereço da bridge de vídeo** para o IP do LXC.

As notificações do sistema de ficheiros não atravessam uma partilha de rede, por isso a bridge também verifica o ficheiro a cada 15 segundos.

## Configuração

### Credenciais da aplicação

A cloud só aceita pedidos assinados com as credenciais da aplicação móvel. Este repositório não as inclui, e o assistente pede-as uma vez:

| Campo | Conteúdo |
|---|---|
| Chave da aplicação | `appKey`, 20 caracteres |
| Chave de assinatura | `{pacote}_{SHA-256 do certificado}_{chave embutida}_{segredo da aplicação}` |
| Chave de canal | `chKey`, 8 caracteres |

O projeto aventproxy explica o que são e como as obter a partir da aplicação: veja o [extrator](https://github.com/thekoma/aventproxy/tree/main/tools/apk-key-extractor) e as [notas sobre a API](https://github.com/thekoma/aventproxy/blob/main/TUYA_API_RE.md).

### Conta

| Campo | Conteúdo |
|---|---|
| Região | Europa, Américas ou China: onde a conta foi criada |
| Indicativo telefónico | Do país escolhido ao criar a conta; `351` para Portugal |
| E-mail e palavra-passe | Os da aplicação Baby Monitor+ |
| Guardar a palavra-passe | Ver [renovação da sessão](#renovação-da-sessão) |

Se a cloud pedir um código de verificação, este chega por e-mail e o assistente pede-o a seguir. Para um segundo intercomunicador, repita a configuração.

### Opções

| Opção | Predefinição | Efeito |
|---|---|---|
| Endereço e porta da bridge | `127.0.0.1`, `38554` | Onde o Home Assistant vai buscar o vídeo |
| Proteger o stream com palavra-passe | sim | Sem ela, qualquer pessoa na rede pode ver a câmara |
| Endereço IP do intercomunicador | automático | Preencha se a descoberta automática não funcionar |
| Tempo de espera dos alertas | 30 s | Quanto tempo o sensor fica ligado depois do último alerta |
| Intervalo entre imagens | 30 s | Durante quanto tempo se reutiliza uma imagem quando ninguém está a ver |

### Renovação da sessão

A cloud não oferece um token de renovação: uma sessão nova exige a palavra-passe e, normalmente, um código por e-mail.

- **Com a palavra-passe guardada**, a integração inicia sessão sozinha quando a anterior expira. Se a cloud exigir um código, pede-o a si.
- **Sem ela**, o Home Assistant mostra o pedido para iniciar sessão novamente.

Em ambos os casos, o controlo local continua enquanto espera. A palavra-passe guardada fica sem encriptação em `.storage` e nas cópias de segurança, por isso a opção vem desligada.

## Exemplos

Os nomes das entidades dependem do nome do aparelho e do idioma; confirme-os na página do dispositivo.

**Notificação com imagem quando há choro:**

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.quarto_som_ou_choro
    to: "on"
actions:
  - action: camera.snapshot
    target: { entity_id: camera.quarto_camara }
    data: { filename: /config/www/bebe.jpg }
  - action: notify.mobile_app_telemovel
    data:
      title: Som no quarto do bebé
      message: "Temperatura: {{ states('sensor.quarto_temperatura_ambiente') }} °C"
      data: { image: /local/bebe.jpg }
```

Os ficheiros em `/config/www` ficam acessíveis sem autenticação a quem chegar ao Home Assistant e souber o endereço.

**Ruído branco (faixa 10) a volume baixo:**

```yaml
actions:
  - action: media_player.volume_set
    target: { entity_id: media_player.quarto_cancoes_de_embalar }
    data: { volume_level: 0.2 }
  - action: media_player.play_media
    target: { entity_id: media_player.quarto_cancoes_de_embalar }
    data: { media_content_type: music, media_content_id: "10" }
```

**Frigate, VLC ou go2rtc:** o endereço é `rtsp://homeassistant:PALAVRA-PASSE@IP:38554/ID`. A palavra-passe e o ID estão em `.avent_bridge_state.json`. Um cliente permanente como o Frigate mantém a câmara sempre a transmitir.

## Limitações

- **Ver a câmara pode interromper uma canção.** O aventproxy observou que uma sessão WebRTC pausa a canção que está a tocar. As imagens dos painéis também abrem uma sessão: aumente o *intervalo entre imagens* se isso o incomodar.
- **Alertas repetidos podem perder-se sem ligação local.** O SCD921 comunica os alertas com um texto fixo, sem hora, que a cloud conserva. Se o alerta só chegar pela cloud, um segundo igual não se distingue do primeiro.
- **Choro e som não se distinguem** no firmware 1.4.0: ambos chegam como som. O atributo `alert_type` indica `cry` se o firmware o disser.
- **O sinal Wi-Fi pode não mudar.** Vários modelos devolvem sempre −75 dBm.
- **Só os protocolos locais 3.3 e 3.4.** Se o aparelho anunciar o 3.5, o registo diz isso e tudo funciona pela cloud.
- **O vídeo precisa da cloud** para começar, embora não para continuar.
- **Sem áudio bidirecional.**
- **Sem som no leitor HLS** do Home Assistant, que não aceita PCMU. Por WebRTC (o go2rtc incluído no Home Assistant), o formato é suportado.

## Resolução de problemas

| Sintoma | O que verificar |
|---|---|
| "A cloud recusou as credenciais da aplicação" | As três credenciais, sem espaços; a chave de assinatura tem quatro partes unidas por `_` |
| "Esta conta não existe na região escolhida" | A região e o indicativo com que a conta foi criada |
| Tudo funciona pela cloud | O Home Assistant e o aparelho têm de estar na mesma rede, com as portas UDP 6666 e 6667 abertas para a descoberta. Em alternativa, indique o IP nas opções |
| Sem vídeo | `docker compose logs avent-bridge`; com `AVENT_LOG_LEVEL=debug` no `.env` há mais detalhe |
| `path=relay` no registo | A bridge não chega diretamente ao aparelho: confirme `network_mode: host` e o isolamento de clientes no Wi-Fi |
| Alertas que nunca chegam | Os interruptores de deteção têm de estar ligados |

Para comunicar um problema, junte o ficheiro de **⋮ → Transferir diagnósticos** do dispositivo. As chaves, a sessão, a conta e os endereços são removidos.

## Segurança

- `.avent_bridge_state.json` contém uma sessão ativa da sua conta. Só o dono o pode ler, mas também vai nas cópias de segurança do Home Assistant.
- O RTSP protege a palavra-passe (Digest), mas não encripta o vídeo. Não abra a porta 38554 à internet.
- O contentor corre sem capacidades, com o sistema de ficheiros só de leitura, e vê a pasta de configuração do Home Assistant só para leitura.

## Remover

1. Em **Definições → Dispositivos e serviços**, elimine a integração. A sessão é apagada do disco.
2. `docker compose down --rmi local`
3. Remova a integração no HACS e reinicie o Home Assistant.

## Desenvolvimento

```bash
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest --cov && ruff check . && mypy
cd bridge && go vet ./... && go test -race ./...
```

`tests/conftest.py` simula o aparelho na rede local, e `bridge/internal/fake` simula a cloud, o broker e a câmara. O código segue as regras da [Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/); `quality_scale.yaml` regista a autoavaliação. Só o projeto Home Assistant atribui níveis, e apenas a integrações do core.

## Créditos

A investigação do protocolo e a documentação dos data points são do [aventproxy](https://github.com/thekoma/aventproxy), de thekoma e colaboradores (MIT). O código deste repositório foi escrito de novo. Os vetores de teste do protocolo local vêm do [tinytuya](https://github.com/jasonacox/tinytuya).

Licença [MIT](LICENSE).
