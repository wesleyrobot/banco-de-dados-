#!/usr/bin/env python3
"""
Sistema de Monitoramento Seguro - Contact System v2.0.1
Monitoramento de saúde, performance e segurança
"""

import asyncio
import aiohttp
import structlog
import psutil
import sqlite3
import smtplib
import os
import json
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from dataclasses import dataclass, asdict

# Configurar logging estruturado
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer()
    ],
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# Configurações
API_URL = os.getenv("API_URL", "http://contact-system:8000")
MONITORING_INTERVAL = int(os.getenv("MONITORING_INTERVAL", "300"))  # 5 minutos
ALERT_EMAIL = os.getenv("ALERT_EMAIL", "")
SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
DATA_DIR = Path("/app/data")
LOGS_DIR = Path("/app/logs")
MONITORING_DIR = Path("/app/monitoring")

# Criar diretório de monitoramento
MONITORING_DIR.mkdir(exist_ok=True)

@dataclass
class HealthMetrics:
    """Métricas de saúde do sistema"""
    timestamp: str
    api_status: bool
    api_response_time: float
    database_status: bool
    database_size: int
    cpu_percent: float
    memory_percent: float
    disk_percent: float
    disk_free_gb: float
    total_contacts: int
    uptime_seconds: float
    active_connections: int
    error_rate_5min: float

@dataclass
class SecurityEvent:
    """Evento de segurança"""
    timestamp: str
    event_type: str
    severity: str
    message: str
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    endpoint: Optional[str] = None

class SystemMonitor:
    """Monitor principal do sistema"""
    
    def __init__(self):
        self.logger = logger
        self.start_time = datetime.now()
        self.last_metrics: Optional[HealthMetrics] = None
        self.alert_history: List[str] = []
        self.session: Optional[aiohttp.ClientSession] = None
    
    async def __aenter__(self):
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            connector=aiohttp.TCPConnector(limit=10, limit_per_host=5)
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
    
    async def check_api_health(self) -> tuple[bool, float]:
        """Verifica saúde da API"""
        if not self.session:
            return False, 0.0
        
        try:
            start_time = datetime.now()
            
            async with self.session.get(f"{API_URL}/health") as response:
                response_time = (datetime.now() - start_time).total_seconds()
                
                if response.status == 200:
                    data = await response.json()
                    return data.get("status") == "healthy", response_time
                else:
                    return False, response_time
                    
        except Exception as e:
            self.logger.error("api_health_check_failed", error=str(e))
            return False, 0.0
    
    async def check_database_health(self) -> tuple[bool, int]:
        """Verifica saúde do banco de dados"""
        db_path = DATA_DIR / "contatos.db"
        
        try:
            if not db_path.exists():
                return False, 0
            
            # Verificar integridade
            conn = sqlite3.connect(str(db_path))
            cursor = conn.cursor()
            
            # Teste de integridade
            cursor.execute("PRAGMA integrity_check;")
            result = cursor.fetchone()
            integrity_ok = result and result[0] == "ok"
            
            # Tamanho do banco
            size = db_path.stat().st_size
            
            conn.close()
            
            return integrity_ok, size
            
        except Exception as e:
            self.logger.error("database_health_check_failed", error=str(e))
            return False, 0
    
    def get_system_metrics(self) -> dict:
        """Obtém métricas do sistema"""
        try:
            # CPU e Memória
            cpu_percent = psutil.cpu_percent(interval=1)
            memory = psutil.virtual_memory()
            
            # Disco
            disk_usage = psutil.disk_usage('/')
            disk_percent = disk_usage.percent
            disk_free_gb = disk_usage.free / (1024**3)
            
            # Uptime
            uptime_seconds = (datetime.now() - self.start_time).total_seconds()
            
            # Conexões de rede
            connections = len([c for c in psutil.net_connections() 
                             if c.status == psutil.CONN_ESTABLISHED])
            
            return {
                "cpu_percent": cpu_percent,
                "memory_percent": memory.percent,
                "disk_percent": disk_percent,
                "disk_free_gb": disk_free_gb,
                "uptime_seconds": uptime_seconds,
                "active_connections": connections
            }
            
        except Exception as e:
            self.logger.error("system_metrics_failed", error=str(e))
            return {
                "cpu_percent": 0.0,
                "memory_percent": 0.0,
                "disk_percent": 0.0,
                "disk_free_gb": 0.0,
                "uptime_seconds": 0.0,
                "active_connections": 0
            }
    
    async def get_api_metrics(self) -> dict:
        """Obtém métricas da API"""
        if not self.session:
            return {"total_contacts": 0, "error_rate_5min": 0.0}
        
        try:
            async with self.session.get(f"{API_URL}/api/estatisticas") as response:
                if response.status == 200:
                    data = await response.json()
                    total_contacts = data.get("total_contatos", 0)
                else:
                    total_contacts = 0
            
            # Calcular taxa de erro dos últimos 5 minutos
            error_rate = await self._calculate_error_rate()
            
            return {
                "total_contacts": total_contacts,
                "error_rate_5min": error_rate
            }
            
        except Exception as e:
            self.logger.error("api_metrics_failed", error=str(e))
            return {"total_contacts": 0, "error_rate_5min": 100.0}
    
    async def _calculate_error_rate(self) -> float:
        """Calcula taxa de erro dos logs nginx"""
        try:
            nginx_log = LOGS_DIR / "nginx" / "access.log"
            if not nginx_log.exists():
                return 0.0
            
            # Ler últimas 1000 linhas do log
            with open(nginx_log, 'r') as f:
                lines = f.readlines()[-1000:]
            
            five_minutes_ago = datetime.now() - timedelta(minutes=5)
            total_requests = 0
            error_requests = 0
            
            for line in lines:
                try:
                    # Parse básico do log nginx
                    parts = line.split()
                    if len(parts) >= 9:
                        status_code = int(parts[8])
                        total_requests += 1
                        
                        if status_code >= 400:
                            error_requests += 1
                            
                except (ValueError, IndexError):
                    continue
            
            if total_requests == 0:
                return 0.0
            
            return (error_requests / total_requests) * 100
            
        except Exception as e:
            self.logger.warning("error_rate_calculation_failed", error=str(e))
            return 0.0
    
    async def collect_metrics(self) -> HealthMetrics:
        """Coleta todas as métricas"""
        timestamp = datetime.now().isoformat()
        
        # Verificar API
        api_status, api_response_time = await self.check_api_health()
        
        # Verificar banco
        db_status, db_size = await self.check_database_health()
        
        # Métricas do sistema
        system_metrics = self.get_system_metrics()
        
        # Métricas da API
        api_metrics = await self.get_api_metrics()
        
        return HealthMetrics(
            timestamp=timestamp,
            api_status=api_status,
            api_response_time=api_response_time,
            database_status=db_status,
            database_size=db_size,
            total_contacts=api_metrics["total_contacts"],
            error_rate_5min=api_metrics["error_rate_5min"],
            **system_metrics
        )
    
    def save_metrics(self, metrics: HealthMetrics):
        """Salva métricas em arquivo"""
        try:
            metrics_file = MONITORING_DIR / f"metrics_{datetime.now().strftime('%Y%m%d')}.jsonl"
            
            with open(metrics_file, 'a') as f:
                f.write(json.dumps(asdict(metrics)) + '\n')
            
            # Manter apenas últimos 7 dias
            self._cleanup_old_metrics()
            
        except Exception as e:
            self.logger.error("save_metrics_failed", error=str(e))
    
    def _cleanup_old_metrics(self):
        """Remove métricas antigas"""
        try:
            cutoff_date = datetime.now() - timedelta(days=7)
            
            for metrics_file in MONITORING_DIR.glob("metrics_*.jsonl"):
                try:
                    file_date = datetime.strptime(
                        metrics_file.stem.split('_')[1], '%Y%m%d'
                    )
                    if file_date < cutoff_date:
                        metrics_file.unlink()
                        
                except (ValueError, IndexError):
                    continue
                    
        except Exception as e:
            self.logger.warning("cleanup_metrics_failed", error=str(e))
    
    async def check_security_events(self) -> List[SecurityEvent]:
        """Verifica eventos de segurança"""
        events = []
        
        try:
            # Verificar logs de erro nginx
            nginx_error_log = LOGS_DIR / "nginx" / "error.log"
            if nginx_error_log.exists():
                events.extend(await self._parse_nginx_errors(nginx_error_log))
            
            # Verificar tentativas de acesso suspeitas
            nginx_access_log = LOGS_DIR / "nginx" / "access.log"
            if nginx_access_log.exists():
                events.extend(await self._detect_suspicious_activity(nginx_access_log))
            
            # Verificar uso de recursos críticos
            if self.last_metrics:
                if self.last_metrics.cpu_percent > 90:
                    events.append(SecurityEvent(
                        timestamp=datetime.now().isoformat(),
                        event_type="resource_exhaustion",
                        severity="high",
                        message=f"CPU usage crítico: {self.last_metrics.cpu_percent:.1f}%"
                    ))
                
                if self.last_metrics.disk_free_gb < 1:
                    events.append(SecurityEvent(
                        timestamp=datetime.now().isoformat(),
                        event_type="disk_space_critical",
                        severity="critical",
                        message=f"Espaço em disco crítico: {self.last_metrics.disk_free_gb:.1f}GB livres"
                    ))
            
        except Exception as e:
            self.logger.error("security_check_failed", error=str(e))
        
        return events
    
    async def _parse_nginx_errors(self, log_file: Path) -> List[SecurityEvent]:
        """Parse de erros do nginx"""
        events = []
        
        try:
            # Ler últimas 100 linhas
            with open(log_file, 'r') as f:
                lines = f.readlines()[-100:]
            
            for line in lines:
                if "error" in line.lower():
                    events.append(SecurityEvent(
                        timestamp=datetime.now().isoformat(),
                        event_type="nginx_error",
                        severity="medium",
                        message=line.strip()[:200]  # Limitar tamanho
                    ))
                    
        except Exception as e:
            self.logger.warning("nginx_error_parse_failed", error=str(e))
        
        return events
    
    async def _detect_suspicious_activity(self, log_file: Path) -> List[SecurityEvent]:
        """Detecta atividade suspeita"""
        events = []
        
        try:
            with open(log_file, 'r') as f:
                lines = f.readlines()[-200:]  # Últimas 200 linhas
            
            # Padrões suspeitos
            suspicious_patterns = [
                ("/api/upload", "POST", 10),  # Muitos uploads
                ("/api/", "GET", 50),         # Muitas chamadas API
                ("4", None, 20),              # Muitos 4xx errors
                ("5", None, 5)                # Poucos 5xx mas críticos
            ]
            
            ip_activity = {}
            
            for line in lines:
                try:
                    parts = line.split()
                    if len(parts) >= 9:
                        ip = parts[0]
                        method = parts[5].strip('"')
                        path = parts[6]
                        status = parts[8]
                        
                        key = f"{ip}:{method}:{path}"
                        if key not in ip_activity:
                            ip_activity[key] = []
                        ip_activity[key].append(status)
                        
                except (ValueError, IndexError):
                    continue
            
            # Verificar padrões suspeitos
            for (pattern_path, pattern_method, threshold) in suspicious_patterns:
                for key, statuses in ip_activity.items():
                    ip, method, path = key.split(':', 2)
                    
                    if pattern_method and method != pattern_method:
                        continue
                    
                    if pattern_path not in path:
                        continue
                    
                    if len(statuses) >= threshold:
                        events.append(SecurityEvent(
                            timestamp=datetime.now().isoformat(),
                            event_type="suspicious_activity",
                            severity="medium",
                            message=f"IP {ip} fez {len(statuses)} requests para {path}",
                            ip_address=ip,
                            endpoint=path
                        ))
                        
        except Exception as e:
            self.logger.warning("suspicious_activity_detection_failed", error=str(e))
        
        return events
    
    async def send_alert(self, message: str, severity: str = "medium"):
        """Envia alerta por email"""
        if not ALERT_EMAIL or not SMTP_USER:
            self.logger.info("alert_not_configured", message=message)
            return
        
        try:
            msg = MIMEMultipart()
            msg['From'] = SMTP_USER
            msg['To'] = ALERT_EMAIL
            msg['Subject'] = f"[{severity.upper()}] Contact System Alert"
            
            body = f"""
Sistema de Contatos - Alerta de Monitoramento

Severidade: {severity.upper()}
Timestamp: {datetime.now().isoformat()}

Mensagem:
{message}

---
Métricas atuais:
{json.dumps(asdict(self.last_metrics) if self.last_metrics else {}, indent=2)}
"""
            
            msg.attach(MIMEText(body, 'plain'))
            
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT)
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
            server.quit()
            
            self.logger.info("alert_sent", recipient=ALERT_EMAIL, severity=severity)
            
        except Exception as e:
            self.logger.error("alert_send_failed", error=str(e))
    
    def should_alert(self, metrics: HealthMetrics) -> List[str]:
        """Determina se deve enviar alertas"""
        alerts = []
        
        # API down
        if not metrics.api_status:
            alerts.append("API não está respondendo")
        
        # Banco corrompido
        if not metrics.database_status:
            alerts.append("Banco de dados com problemas de integridade")
        
        # Performance crítica
        if metrics.api_response_time > 5.0:
            alerts.append(f"API com latência alta: {metrics.api_response_time:.1f}s")
        
        if metrics.cpu_percent > 90:
            alerts.append(f"CPU crítico: {metrics.cpu_percent:.1f}%")
        
        if metrics.memory_percent > 90:
            alerts.append(f"Memória crítica: {metrics.memory_percent:.1f}%")
        
        if metrics.disk_free_gb < 1:
            alerts.append(f"Disco crítico: {metrics.disk_free_gb:.1f}GB livres")
        
        if metrics.error_rate_5min > 20:
            alerts.append(f"Taxa de erro alta: {metrics.error_rate_5min:.1f}%")
        
        return alerts
    
    async def run_monitoring_cycle(self):
        """Executa um ciclo completo de monitoramento"""
        try:
            # Coletar métricas
            metrics = await self.collect_metrics()
            
            # Salvar métricas
            self.save_metrics(metrics)
            
            # Log das métricas principais
            self.logger.info(
                "monitoring_cycle_completed",
                api_status=metrics.api_status,
                api_response_time=metrics.api_response_time,
                cpu_percent=metrics.cpu_percent,
                memory_percent=metrics.memory_percent,
                disk_free_gb=metrics.disk_free_gb,
                total_contacts=metrics.total_contacts,
                error_rate=metrics.error_rate_5min
            )
            
            # Verificar alertas
            alerts = self.should_alert(metrics)
            for alert in alerts:
                alert_hash = hashlib.md5(alert.encode()).hexdigest()
                
                # Evitar spam de alertas (máximo 1 por hora do mesmo tipo)
                if alert_hash not in self.alert_history:
                    await self.send_alert(alert, "high")
                    self.alert_history.append(alert_hash)
                    
                    # Manter apenas últimos 10 alertas
                    self.alert_history = self.alert_history[-10:]
            
            # Verificar eventos de segurança
            security_events = await self.check_security_events()
            for event in security_events:
                if event.severity in ["high", "critical"]:
                    await self.send_alert(
                        f"Evento de Segurança: {event.message}",
                        event.severity
                    )
            
            # Salvar última métrica
            self.last_metrics = metrics
            
        except Exception as e:
            self.logger.error("monitoring_cycle_failed", error=str(e))
    
    async def generate_health_report(self) -> dict:
        """Gera relatório de saúde"""
        if not self.last_metrics:
            return {"error": "Nenhuma métrica disponível"}
        
        # Calcular status geral
        issues = self.should_alert(self.last_metrics)
        overall_status = "healthy" if not issues else "unhealthy"
        
        # Calcular uptime em formato legível
        uptime_hours = self.last_metrics.uptime_seconds / 3600
        
        return {
            "overall_status": overall_status,
            "timestamp": self.last_metrics.timestamp,
            "issues": issues,
            "metrics": {
                "api_status": self.last_metrics.api_status,
                "api_response_time": f"{self.last_metrics.api_response_time:.2f}s",
                "database_status": self.last_metrics.database_status,
                "database_size": f"{self.last_metrics.database_size / 1024 / 1024:.1f}MB",
                "cpu_usage": f"{self.last_metrics.cpu_percent:.1f}%",
                "memory_usage": f"{self.last_metrics.memory_percent:.1f}%",
                "disk_free": f"{self.last_metrics.disk_free_gb:.1f}GB",
                "uptime": f"{uptime_hours:.1f}h",
                "total_contacts": self.last_metrics.total_contacts,
                "error_rate_5min": f"{self.last_metrics.error_rate_5min:.1f}%"
            }
        }

class PerformanceAnalyzer:
    """Analisador de performance"""
    
    def __init__(self):
        self.logger = logger
    
    def analyze_daily_metrics(self, date: str) -> dict:
        """Analisa métricas de um dia específico"""
        try:
            metrics_file = MONITORING_DIR / f"metrics_{date}.jsonl"
            if not metrics_file.exists():
                return {"error": "Dados não encontrados para a data"}
            
            metrics_data = []
            with open(metrics_file, 'r') as f:
                for line in f:
                    try:
                        metrics_data.append(json.loads(line.strip()))
                    except json.JSONDecodeError:
                        continue
            
            if not metrics_data:
                return {"error": "Nenhum dado válido encontrado"}
            
            # Calcular estatísticas
            api_response_times = [m["api_response_time"] for m in metrics_data if m["api_status"]]
            cpu_values = [m["cpu_percent"] for m in metrics_data]
            memory_values = [m["memory_percent"] for m in metrics_data]
            error_rates = [m["error_rate_5min"] for m in metrics_data]
            
            return {
                "date": date,
                "total_measurements": len(metrics_data),
                "api_uptime_percent": (len(api_response_times) / len(metrics_data)) * 100,
                "avg_response_time": sum(api_response_times) / len(api_response_times) if api_response_times else 0,
                "max_response_time": max(api_response_times) if api_response_times else 0,
                "avg_cpu": sum(cpu_values) / len(cpu_values),
                "max_cpu": max(cpu_values),
                "avg_memory": sum(memory_values) / len(memory_values),
                "max_memory": max(memory_values),
                "avg_error_rate": sum(error_rates) / len(error_rates) if error_rates else 0,
                "max_error_rate": max(error_rates) if error_rates else 0
            }
            
        except Exception as e:
            self.logger.error("daily_analysis_failed", date=date, error=str(e))
            return {"error": f"Erro na análise: {str(e)}"}

async def main():
    """Função principal do monitoramento"""
    logger.info("monitoring_system_started", interval=MONITORING_INTERVAL)
    
    async with SystemMonitor() as monitor:
        while True:
            try:
                await monitor.run_monitoring_cycle()
                
                # Aguardar próximo ciclo
                await asyncio.sleep(MONITORING_INTERVAL)
                
            except KeyboardInterrupt:
                logger.info("monitoring_system_stopped")
                break
            except Exception as e:
                logger.error("monitoring_system_error", error=str(e))
                await asyncio.sleep(60)  # Aguardar 1 minuto antes de tentar novamente

if __name__ == "__main__":
    asyncio.run(main())