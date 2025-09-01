#!/bin/bash

# Script de Deploy Seguro para DigitalOcean
# Sistema de Contatos v2.0.1

set -euo pipefail  # Fail on error, undefined vars, pipe failures

# Configurações
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_NAME="contact-system"
COMPOSE_FILE="docker-compose-prod.yml"
BACKUP_DIR="./backups"
LOG_FILE="./logs/deploy.log"

# Cores para output
readonly RED='\033[0;31m'
readonly GREEN='\033[0;32m'
readonly YELLOW='\033[1;33m'
readonly BLUE='\033[0;34m'
readonly NC='\033[0m'

# Função de logging
log() {
    local level="$1"
    shift
    local message="$*"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo -e "${timestamp} [${level}] ${message}" | tee -a "${LOG_FILE}"
}

log_info() { log "INFO" "${BLUE}$*${NC}"; }
log_success() { log "SUCCESS" "${GREEN}$*${NC}"; }
log_warning() { log "WARNING" "${YELLOW}$*${NC}"; }
log_error() { log "ERROR" "${RED}$*${NC}"; }

# Verificar se é root (não recomendado)
check_user() {
    if [[ $EUID -eq 0 ]]; then
        log_error "Não execute como root. Use um usuário normal com Docker configurado."
        exit 1
    fi
}

# Verificar dependências
check_dependencies() {
    log_info "Verificando dependências..."
    
    local missing_deps=()
    
    if ! command -v docker &> /dev/null; then
        missing_deps+=("docker")
    fi
    
    if ! command -v docker-compose &> /dev/null && ! docker compose version &> /dev/null; then
        missing_deps+=("docker-compose")
    fi
    
    if ! command -v curl &> /dev/null; then
        missing_deps+=("curl")
    fi
    
    if ! command -v openssl &> /dev/null; then
        missing_deps+=("openssl")
    fi
    
    if [[ ${#missing_deps[@]} -ne 0 ]]; then
        log_error "Dependências faltando: ${missing_deps[*]}"
        log_info "Instale as dependências e tente novamente"
        exit 1
    fi
    
    # Verificar se usuário está no grupo docker
    if ! groups | grep -q docker; then
        log_error "Usuário não está no grupo docker"
        log_info "Execute: sudo usermod -aG docker \$USER && newgrp docker"
        exit 1
    fi
    
    log_success "Dependências verificadas"
}

# Verificar estrutura do projeto
check_project_structure() {
    log_info "Verificando estrutura do projeto..."
    
    local required_files=(
        "main.py"
        "requirements-prod.txt"
        "Dockerfile.prod" 
        "docker-compose-prod.yml"
        "nginx-prod.conf"
        ".env.production"
    )
    
    local missing_files=()
    
    for file in "${required_files[@]}"; do
        if [[ ! -f "$file" ]]; then
            missing_files+=("$file")
        fi
    done
    
    if [[ ${#missing_files[@]} -ne 0 ]]; then
        log_error "Arquivos obrigatórios não encontrados: ${missing_files[*]}"
        exit 1
    fi
    
    # Criar diretórios necessários
    local dirs=("data" "uploads" "exports" "logs" "ssl" "backups" "secrets" "monitoring")
    for dir in "${dirs[@]}"; do
        mkdir -p "$dir"
        chmod 750 "$dir"
    done
    
    log_success "Estrutura do projeto verificada"
}

# Configurar secrets
setup_secrets() {
    log_info "Configurando secrets..."
    
    if [[ ! -f "secrets/secret_key.txt" ]]; then
        mkdir -p secrets
        openssl rand -base64 32 > secrets/secret_key.txt
        chmod 600 secrets/secret_key.txt
        log_success "Secret key gerada"
    fi
    
    # Gerar DH parameters se não existir
    if [[ ! -f "ssl/dhparam.pem" ]]; then
        log_info "Gerando DH parameters (pode demorar alguns minutos)..."
        openssl dhparam -out ssl/dhparam.pem 2048
        chmod 644 ssl/dhparam.pem
        log_success "DH parameters gerados"
    fi
}

# Configurar SSL
setup_ssl() {
    log_info "Configurando SSL..."
    
    if [[ ! -f "ssl/server.key" ]] || [[ ! -f "ssl/server.crt" ]]; then
        log_info "Gerando certificados SSL auto-assinados..."
        
        # Obter IP público do servidor
        SERVER_IP=$(curl -s http://ipinfo.io/ip 2>/dev/null || echo "localhost")
        
        openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
            -keyout ssl/server.key \
            -out ssl/server.crt \
            -subj "/C=BR/ST=SP/L=Sao Paulo/O=Contact System/OU=IT/CN=${SERVER_IP}" \
            -addext "subjectAltName=IP:${SERVER_IP},DNS:localhost"
        
        chmod 600 ssl/server.key
        chmod 644 ssl/server.crt
        
        log_warning "Certificados auto-assinados gerados para IP: ${SERVER_IP}"
        log_info "Para produção, configure Let's Encrypt ou certificados válidos"
    fi
}

# Verificar configuração de environment
check_environment() {
    log_info "Verificando configurações de ambiente..."
    
    if [[ -f ".env.production" ]]; then
        # Verificar se SECRET_KEY não é o padrão
        if grep -q "sua_chave_secreta" .env.production; then
            log_warning "SECRET_KEY usando valor padrão. Atualizando..."
            SECRET_KEY=$(openssl rand -base64 32)
            sed -i "s/SECRET_KEY=.*/SECRET_KEY=${SECRET_KEY}/" .env.production
        fi
        
        # Definir ALLOWED_HOSTS se não estiver configurado
        if ! grep -q "^ALLOWED_HOSTS=" .env.production; then
            SERVER_IP=$(curl -s http://ipinfo.io/ip 2>/dev/null || echo "localhost")
            echo "ALLOWED_HOSTS=localhost,127.0.0.1,${SERVER_IP}" >> .env.production
            log_info "ALLOWED_HOSTS configurado para IP: ${SERVER_IP}"
        fi
    fi
}

# Fazer backup se dados existirem
backup_existing_data() {
    if [[ -f "data/contatos.db" ]]; then
        log_info "Fazendo backup dos dados existentes..."
        
        local backup_name="backup_$(date +%Y%m%d_%H%M%S).tar.gz"
        tar -czf "${BACKUP_DIR}/${backup_name}" data/
        
        if [[ -f "${BACKUP_DIR}/${backup_name}" ]]; then
            log_success "Backup criado: ${backup_name}"
        else
            log_error "Falha ao criar backup"
            exit 1
        fi
    fi
}

# Verificar portas em uso
check_ports() {
    log_info "Verificando portas..."
    
    local ports=(80 443)
    local ports_in_use=()
    
    for port in "${ports[@]}"; do
        if netstat -tuln 2>/dev/null | grep -q ":${port} " || ss -tuln 2>/dev/null | grep -q ":${port} "; then
            ports_in_use+=("$port")
        fi
    done
    
    if [[ ${#ports_in_use[@]} -ne 0 ]]; then
        log_warning "Portas em uso: ${ports_in_use[*]}"
        read -p "Continuar mesmo assim? (y/N): " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            log_info "Deploy cancelado pelo usuário"
            exit 0
        fi
    fi
}

# Deploy da aplicação
deploy_application() {
    log_info "Iniciando deploy da aplicação..."
    
    # Parar containers existentes
    log_info "Parando containers existentes..."
    docker-compose -f "${COMPOSE_FILE}" down --remove-orphans 2>/dev/null || true
    
    # Limpar imagens antigas
    log_info "Limpando imagens antigas..."
    docker image prune -f >/dev/null 2>&1 || true
    
    # Build das imagens
    log_info "Construindo imagens Docker..."
    if ! docker-compose -f "${COMPOSE_FILE}" build --no-cache; then
        log_error "Falha no build das imagens"
        exit 1
    fi
    
    # Iniciar serviços
    log_info "Iniciando serviços..."
    if ! docker-compose -f "${COMPOSE_FILE}" up -d; then
        log_error "Falha ao iniciar serviços"
        show_logs
        exit 1
    fi
    
    log_success "Serviços iniciados"
}

# Aguardar serviços ficarem prontos
wait_for_services() {
    log_info "Aguardando serviços ficarem prontos..."
    
    local max_attempts=30
    local attempt=0
    
    while [[ $attempt -lt $max_attempts ]]; do
        if curl -f -s -k https://localhost/health >/dev/null 2>&1 || curl -f -s http://localhost/health >/dev/null 2>&1; then
            log_success "Serviços estão respondendo"
            return 0
        fi
        
        ((attempt++))
        if [[ $((attempt % 5)) -eq 0 ]]; then
            log_info "Aguardando... tentativa ${attempt}/${max_attempts}"
        fi
        
        sleep 2
    done
    
    log_error "Timeout aguardando serviços ficarem prontos"
    show_logs
    return 1
}

# Verificar saúde dos serviços
health_check() {
    log_info "Verificando saúde dos serviços..."
    
    # Verificar containers
    local containers=(contact_system_secure contact_nginx contact_backup)
    local unhealthy_containers=()
    
    for container in "${containers[@]}"; do
        if ! docker ps --format "table {{.Names}}\t{{.Status}}" | grep -q "^${container}.*Up"; then
            unhealthy_containers+=("$container")
        fi
    done
    
    if [[ ${#unhealthy_containers[@]} -ne 0 ]]; then
        log_error "Containers não saudáveis: ${unhealthy_containers[*]}"
        return 1
    fi
    
    # Testar endpoints
    local endpoints=("/health" "/")
    
    for endpoint in "${endpoints[@]}"; do
        if ! curl -f -s -k "https://localhost${endpoint}" >/dev/null 2>&1; then
            log_warning "Endpoint ${endpoint} não respondendo via HTTPS"
            if ! curl -f -s "http://localhost${endpoint}" >/dev/null 2>&1; then
                log_error "Endpoint ${endpoint} não respondendo via HTTP"
                return 1
            fi
        fi
    done
    
    log_success "Todos os serviços estão saudáveis"
    return 0
}

# Mostrar logs em caso de erro
show_logs() {
    log_info "Últimas 20 linhas dos logs:"
    echo "========================"
    docker-compose -f "${COMPOSE_FILE}" logs --tail=20 || true
    echo "========================"
}

# Mostrar informações finais
show_final_info() {
    local server_ip=$(curl -s http://ipinfo.io/ip 2>/dev/null || echo "localhost")
    
    echo
    echo "=================================="
    log_success "DEPLOY CONCLUÍDO COM SUCESSO!"
    echo "=================================="
    echo
    echo "🌐 URLS DE ACESSO:"
    echo "   HTTP:  http://${server_ip}"
    echo "   HTTPS: https://${server_ip} (certificado auto-assinado)"
    echo "   API:   https://${server_ip}/docs"
    echo "   Health: https://${server_ip}/health"
    echo
    echo "🔐 AUTENTICAÇÃO:"
    echo "   Token: $(head -c 32 secrets/secret_key.txt | base64 | tr -d '\n')"
    echo "   Use no header: Authorization: Bearer <token>"
    echo
    echo "🐳 GERENCIAMENTO DOCKER:"
    echo "   Status:    docker-compose -f ${COMPOSE_FILE} ps"
    echo "   Logs:      docker-compose -f ${COMPOSE_FILE} logs -f"
    echo "   Parar:     docker-compose -f ${COMPOSE_FILE} down"
    echo "   Reiniciar: docker-compose -f ${COMPOSE_FILE} restart"
    echo
    echo "📁 DIRETÓRIOS:"
    echo "   Dados:    ./data/"
    echo "   Uploads:  ./uploads/"
    echo "   Exports:  ./exports/"  
    echo "   Logs:     ./logs/"
    echo "   Backups:  ./backups/"
    echo
    echo "⚠️  PRÓXIMOS PASSOS RECOMENDADOS:"
    echo "   1. Configurar certificados SSL válidos (Let's Encrypt)"
    echo "   2. Configurar firewall (ufw allow 80,443/tcp)"
    echo "   3. Configurar monitoramento de logs"
    echo "   4. Testar backup/restore"
    echo "   5. Configurar alertas por email"
    echo
    echo "📊 MONITORAMENTO:"
    echo "   Logs: tail -f logs/deploy.log"
    echo "   Sistema: docker stats"
    echo
}

# Limpeza em caso de erro
cleanup_on_error() {
    log_error "Deploy falhou. Limpando..."
    docker-compose -f "${COMPOSE_FILE}" down --remove-orphans 2>/dev/null || true
    exit 1
}

# Função principal
main() {
    # Capturar sinais para limpeza
    trap cleanup_on_error ERR INT TERM
    
    log_info "Iniciando deploy seguro - $(date)"
    
    # Verificações pré-deploy
    check_user
    check_dependencies
    check_project_structure
    check_environment
    check_ports
    
    # Configurações
    setup_secrets
    setup_ssl
    
    # Backup e deploy
    backup_existing_data
    deploy_application
    
    # Verificações pós-deploy
    if wait_for_services && health_check; then
        show_final_info
        
        # Oferecer opções pós-deploy
        echo
        read -p "Deseja ver os logs em tempo real? (y/N): " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            log_info "Iniciando monitoramento de logs (Ctrl+C para sair)..."
            docker-compose -f "${COMPOSE_FILE}" logs -f
        fi
    else
        log_error "Deploy falhou na verificação final"
        show_logs
        exit 1
    fi
}

# Executar função principal
main "$@"