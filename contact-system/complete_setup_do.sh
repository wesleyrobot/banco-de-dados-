# docker-entrypoint.sh - Script de inicialização do container
#!/bin/bash

set -euo pipefail

# Função de log
log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
}

log "Iniciando Contact System v2.0.1..."

# Verificar diretórios
for dir in data uploads exports logs; do
    if [ ! -d "/app/$dir" ]; then
        mkdir -p "/app/$dir"
        chmod 750 "/app/$dir"
    fi
done

# Criar banco se não existir
if [ ! -f "/app/data/contatos.db" ]; then
    log "Inicializando banco de dados..."
    python -c "
from main import Base, engine
Base.metadata.create_all(bind=engine)
print('Banco de dados inicializado')
"
fi

# Verificar integridade do banco
log "Verificando integridade do banco..."
python -c "
import sqlite3
conn = sqlite3.connect('/app/data/contatos.db')
result = conn.execute('PRAGMA integrity_check;').fetchone()
if result[0] != 'ok':
    raise Exception('Banco corrompido')
conn.close()
print('Banco íntegro')
"

# Definir workers baseado em CPU disponível
if [ -z "${MAX_WORKERS:-}" ]; then
    MAX_WORKERS=$(python -c "import os; print(max(2, min(4, os.cpu_count() or 2)))")
fi

log "Iniciando aplicação com $MAX_WORKERS workers..."

# Executar aplicação
exec gunicorn main:app \
    --worker-class uvicorn.workers.UvicornWorker \
    --workers $MAX_WORKERS \
    --bind 0.0.0.0:8000 \
    --timeout ${WORKER_TIMEOUT:-300} \
    --keepalive ${KEEP_ALIVE:-2} \
    --max-requests 1000 \
    --max-requests-jitter 100 \
    --preload \
    --access-logfile - \
    --error-logfile - \
    --log-level info

---

# Dockerfile.monitoring - Container para monitoramento
FROM python:3.11-alpine

WORKDIR /app

# Instalar dependências mínimas
RUN apk add --no-cache curl

# Instalar dependências Python
RUN pip install --no-cache-dir \
    aiohttp==3.9.1 \
    structlog==23.2.0 \
    psutil==5.9.6

# Copiar script de monitoramento
COPY monitoring.py .

# Criar usuário não-root
RUN addgroup -g 1000 appgroup && \
    adduser -D -u 1000 -G appgroup appuser

USER appuser

# Health check
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD python -c "import asyncio; asyncio.run(print('ok'))" || exit 1

CMD ["python", "monitoring.py"]

---

# setup_digitalocean.sh - Setup inicial para DigitalOcean
#!/bin/bash

set -euo pipefail

echo "🌊 SETUP DIGITALOCEAN - CONTACT SYSTEM v2.0.1"
echo "=============================================="

# Verificar se está rodando no DigitalOcean
if ! curl -s --connect-timeout 5 http://169.254.169.254/metadata/v1/hostname > /dev/null; then
    echo "⚠️  Este script é otimizado para DigitalOcean droplets"
    read -p "Continuar mesmo assim? (y/N): " -n 1 -r
    echo
    [[ ! $REPLY =~ ^[Yy]$ ]] && exit 0
fi

# Obter informações do servidor
SERVER_IP=$(curl -s http://ipinfo.io/ip 2>/dev/null || curl -s http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address)
HOSTNAME=$(hostname)

echo "🖥️  Servidor: $HOSTNAME"
echo "🌐 IP Público: $SERVER_IP"

# Atualizar sistema
echo "📦 Atualizando sistema..."
sudo apt update && sudo apt upgrade -y

# Instalar dependências
echo "🔧 Instalando dependências..."
sudo apt install -y \
    curl \
    wget \
    git \
    unzip \
    htop \
    ufw \
    fail2ban \
    docker.io \
    docker-compose-plugin \
    nginx \
    certbot \
    python3-certbot-nginx

# Configurar Docker
echo "🐳 Configurando Docker..."
sudo systemctl enable docker
sudo systemctl start docker
sudo usermod -aG docker $USER

# Configurar UFW Firewall
echo "🔥 Configurando firewall..."
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow ssh
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

# Configurar Fail2Ban
echo "🛡️  Configurando Fail2Ban..."
sudo systemctl enable fail2ban
sudo systemctl start fail2ban

# Otimizações de sistema
echo "⚡ Aplicando otimizações..."

# Configurar swap se não existir
if [ ! -f /swapfile ]; then
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
fi

# Otimizar kernel
sudo tee -a /etc/sysctl.conf << 'EOF'

# Contact System optimizations
net.core.somaxconn = 65535
net.core.netdev_max_backlog = 5000
net.ipv4.tcp_max_syn_backlog = 65535
net.ipv4.tcp_fin_timeout = 30
net.ipv4.tcp_keepalive_time = 120
net.ipv4.tcp_keepalive_probes = 3
net.ipv4.tcp_keepalive_intvl = 15
vm.swappiness = 10
EOF

sudo sysctl -p

# Criar usuário para aplicação
if ! id "contactapp" &>/dev/null; then
    sudo useradd -r -s /bin/bash -d /opt/contact-system contactapp
    sudo usermod -aG docker contactapp
fi

# Configurar diretório da aplicação
sudo mkdir -p /opt/contact-system
sudo chown contactapp:contactapp /opt/contact-system

echo "✅ Setup base concluído!"
echo ""
echo "📋 PRÓXIMOS PASSOS:"
echo "1. Faça logout/login para aplicar grupo docker"
echo "2. Clone o projeto em /opt/contact-system/"
echo "3. Configure .env.production com seus dados"
echo "4. Execute deploy.sh"
echo ""
echo "🔗 URLs de acesso:"
echo "   HTTP:  http://$SERVER_IP"
echo "   HTTPS: https://$SERVER_IP (após SSL)"
echo ""

---

# ssl_letsencrypt.sh - Configurar Let's Encrypt
#!/bin/bash

set -euo pipefail

DOMAIN="$1"

if [ -z "$DOMAIN" ]; then
    echo "Uso: $0 seu-dominio.com"
    exit 1
fi

echo "🔒 CONFIGURANDO SSL LET'S ENCRYPT"
echo "================================="
echo "Domínio: $DOMAIN"

# Verificar se nginx está instalado
if ! command -v nginx &> /dev/null; then
    echo "❌ Nginx não encontrado. Execute setup_digitalocean.sh primeiro"
    exit 1
fi

# Parar nginx temporariamente
sudo systemctl stop nginx

# Obter certificado
echo "📜 Obtendo certificado SSL..."
sudo certbot certonly --standalone \
    --agree-tos \
    --register-unsafely-without-email \
    -d "$DOMAIN"

if [ $? -eq 0 ]; then
    echo "✅ Certificado obtido com sucesso!"
    
    # Copiar certificados para diretório do projeto
    sudo cp "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ssl/server.crt
    sudo cp "/etc/letsencrypt/live/$DOMAIN/privkey.pem" ssl/server.key
    sudo chown $USER:$USER ssl/server.crt ssl/server.key
    chmod 644 ssl/server.crt
    chmod 600 ssl/server.key
    
    # Configurar renovação automática
    echo "0 12 * * * /usr/bin/certbot renew --quiet" | sudo crontab -
    
    # Atualizar .env.production
    sed -i "s/ALLOWED_HOSTS=.*/ALLOWED_HOSTS=localhost,127.0.0.1,$DOMAIN/" .env.production
    
    echo "✅ SSL configurado para $DOMAIN"
    echo "📝 .env.production atualizado"
    echo "🔄 Execute deploy.sh para aplicar as mudanças"
else
    echo "❌ Falha ao obter certificado"
    exit 1
fi

# Reiniciar nginx
sudo systemctl start nginx

---

# backup_restore.sh - Script de backup/restore
#!/bin/bash

set -euo pipefail

COMMAND="$1"
BACKUP_FILE="${2:-}"

case "$COMMAND" in
    "backup")
        echo "💾 Criando backup completo..."
        
        TIMESTAMP=$(date +%Y%m%d_%H%M%S)
        BACKUP_NAME="contact_system_backup_$TIMESTAMP.tar.gz"
        
        # Parar aplicação
        docker-compose -f docker-compose-prod.yml stop contact-system
        
        # Criar backup
        tar -czf "backups/$BACKUP_NAME" \
            data/ \
            uploads/ \
            logs/ \
            .env.production \
            ssl/
        
        # Reiniciar aplicação
        docker-compose -f docker-compose-prod.yml start contact-system
        
        echo "✅ Backup criado: backups/$BACKUP_NAME"
        ;;
    
    "restore")
        if [ -z "$BACKUP_FILE" ]; then
            echo "Uso: $0 restore backup_file.tar.gz"
            exit 1
        fi
        
        if [ ! -f "$BACKUP_FILE" ]; then
            echo "❌ Arquivo não encontrado: $BACKUP_FILE"
            exit 1
        fi
        
        echo "🔄 Restaurando backup: $BACKUP_FILE"
        
        # Parar aplicação
        docker-compose -f docker-compose-prod.yml down
        
        # Fazer backup dos dados atuais
        CURRENT_BACKUP="backups/pre_restore_$(date +%Y%m%d_%H%M%S).tar.gz"
        tar -czf "$CURRENT_BACKUP" data/ uploads/ logs/ 2>/dev/null || true
        
        # Restaurar backup
        tar -xzf "$BACKUP_FILE"
        
        # Reiniciar aplicação
        docker-compose -f docker-compose-prod.yml up -d
        
        echo "✅ Backup restaurado com sucesso!"
        echo "📦 Backup dos dados anteriores: $CURRENT_BACKUP"
        ;;
    
    *)
        echo "Uso: $0 {backup|restore} [backup_file]"
        exit 1
        ;;
esac

---

# INSTRUÇÕES_DIGITALOCEAN.md

# Deploy no DigitalOcean - Guia Completo

## 1. Criar Droplet

### Especificações Recomendadas:
- **Plano**: Regular Performance
- **CPU/RAM**: 2 vCPUs, 4GB RAM (mínimo 2GB)
- **Armazenamento**: 80GB SSD
- **Sistema**: Ubuntu 22.04 LTS
- **Região**: Escolha próxima aos usuários

### Configurações Iniciais:
```bash
# Conectar via SSH
ssh root@SEU_IP

# Executar setup inicial
curl -fsSL https://raw.githubusercontent.com/seu-repo/setup_digitalocean.sh | bash
```

## 2. Configurar Domínio (Opcional)

### No painel do DigitalOcean:
1. Adicionar domínio em "Networking > Domains"
2. Configurar DNS records:
   - A record: @ → SEU_IP
   - A record: www → SEU_IP

### Configurar SSL:
```bash
./ssl_letsencrypt.sh seudominio.com
```

## 3. Deploy da Aplicação

```bash
# Clonar projeto
git clone https://github.com/seu-repo/contact-system.git
cd contact-system

# Configurar environment
cp .env.production .env
nano .env  # Editar com suas configurações

# Executar deploy
chmod +x deploy.sh
./deploy.sh
```

## 4. Monitoramento

### Verificar status:
```bash
# Status dos containers
docker-compose -f docker-compose-prod.yml ps

# Logs em tempo real
docker-compose -f docker-compose-prod.yml logs -f

# Métricas do sistema
docker stats
```

### Endpoints de monitoramento:
- Health: https://seudominio.com/health
- Logs: ./logs/
- Métricas: ./monitoring/

## 5. Manutenção

### Backup:
```bash
./backup_restore.sh backup
```

### Atualização:
```bash
git pull
./deploy.sh
```

### Troubleshooting:
```bash
# Reiniciar tudo
docker-compose -f docker-compose-prod.yml restart

# Logs de erro
tail -f logs/deploy.log
```

## 6. Segurança

### Configurações aplicadas automaticamente:
- Firewall UFW configurado
- Fail2Ban para proteção SSH
- SSL/TLS obrigatório
- Rate limiting
- Headers de segurança
- Validação rigorosa de dados

### Monitoramento de segurança:
- Logs estruturados
- Alertas automáticos
- Detecção de atividade suspeita
- Backup automático

## 7. Custos Estimados (DigitalOcean)

- Droplet 2GB: $12/mês
- Droplet 4GB: $24/mês  
- Domínio: ~$12/ano
- SSL Let's Encrypt: Grátis

Total mensal: $12-24 USD

---

🚀 Sistema pronto para produção com todas as correções de segurança implementadas!