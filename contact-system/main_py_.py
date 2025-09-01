"""
Sistema Completo de Contatos - Versão Segura
Correções de segurança, performance e boas práticas
"""

from fastapi import FastAPI, File, UploadFile, HTTPException, Request, Query, Depends, Security, status
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import create_engine, Column, String, Integer, Boolean, DateTime, Text, CHAR, VARCHAR, func, or_
from sqlalchemy.orm import sessionmaker, declarative_base, Session
from sqlalchemy.exc import SQLAlchemyError
from contextlib import contextmanager
from pydantic import BaseModel, validator, EmailStr
from passlib.context import CryptContext
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
import pandas as pd
import os
import shutil
import re
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
import logging
import structlog
import secrets
import hashlib
import tempfile
from pathlib import Path
import bleach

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

# Configurações seguras
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./data/contatos.db")
UPLOAD_FOLDER = Path(os.getenv("UPLOAD_FOLDER", "./uploads"))
EXPORT_FOLDER = Path(os.getenv("EXPORT_FOLDER", "./exports"))
SECRET_KEY = os.getenv("SECRET_KEY", secrets.token_urlsafe(32))
MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_SIZE", "52428800"))  # 50MB
ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "localhost").split(",")

# Criar diretórios com permissões seguras
for folder in [UPLOAD_FOLDER, EXPORT_FOLDER, Path("./data"), Path("./logs")]:
    folder.mkdir(parents=True, exist_ok=True, mode=0o750)

# Rate limiting
limiter = Limiter(key_func=get_remote_address)

# Configurar banco de dados com pool de conexões
engine = create_engine(
    DATABASE_URL, 
    echo=False,
    pool_size=20,
    max_overflow=30,
    pool_pre_ping=True,
    pool_recycle=3600
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Context manager para sessões seguras
@contextmanager
def get_db_session():
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

# Dependency para FastAPI
def get_db():
    with get_db_session() as session:
        yield session

# Autenticação simples com token
security = HTTPBearer()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Token simples para demonstração (em produção usar JWT com Redis)
VALID_TOKENS = {
    hashlib.sha256(SECRET_KEY.encode()).hexdigest()[:32]: "admin"
}

async def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)):
    token = credentials.credentials
    if token not in VALID_TOKENS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return VALID_TOKENS[token]

# Modelos Pydantic para validação
class ContatoBase(BaseModel):
    nome_do_contato: Optional[str] = None
    primeiro_nome: Optional[str] = None
    razao_social: Optional[str] = None
    nome_da_empresa: Optional[str] = None
    telefone1: Optional[str] = None
    telefone2: Optional[str] = None
    telefone3: Optional[str] = None
    email1: Optional[EmailStr] = None
    email2: Optional[EmailStr] = None
    cidade: Optional[str] = None
    endereco: Optional[str] = None
    estado: Optional[str] = None
    cep: Optional[str] = None
    cnpj_ou_cpf: Optional[str] = None

    @validator('nome_do_contato', 'primeiro_nome', 'razao_social', 'nome_da_empresa')
    def validate_text_fields(cls, v):
        if v:
            if len(v) > 255:
                raise ValueError('Texto muito longo (máximo 255 caracteres)')
            # Sanitizar HTML/JavaScript
            v = bleach.clean(v, tags=[], attributes={}, strip=True)
            if re.search(r'[<>"\']', v):
                raise ValueError('Caracteres não permitidos')
        return v

    @validator('telefone1', 'telefone2', 'telefone3')
    def validate_phone(cls, v):
        if v:
            if not re.match(r'^\d{11}$', v):
                raise ValueError('Telefone deve ter exatos 11 dígitos')
        return v

    @validator('estado')
    def validate_state(cls, v):
        if v:
            if not re.match(r'^[A-Z]{2}$', v):
                raise ValueError('Estado deve ser sigla de 2 letras maiúsculas')
        return v

    @validator('cep')
    def validate_cep(cls, v):
        if v:
            if not re.match(r'^\d{8}$', v):
                raise ValueError('CEP deve ter exatos 8 dígitos')
        return v

# Modelo do banco de dados
class Contato(Base):
    __tablename__ = "contatos"
    
    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    nome_do_contato = Column(VARCHAR(255), index=True)
    primeiro_nome = Column(VARCHAR(100))
    razao_social = Column(VARCHAR(255), index=True)
    nome_da_empresa = Column(VARCHAR(255))
    telefone1 = Column(CHAR(11), index=True)
    tel1_f_m = Column(CHAR(1))
    telefone2 = Column(CHAR(11))
    tel2_f_m = Column(CHAR(1))
    telefone3 = Column(CHAR(11))
    tel3_f_m = Column(CHAR(1))
    email1 = Column(VARCHAR(320), index=True)
    email2 = Column(VARCHAR(320))
    cidade = Column(VARCHAR(100), index=True)
    endereco = Column(Text)
    estado = Column(CHAR(2), index=True)
    cep = Column(CHAR(8), index=True)
    cnpj_ou_cpf = Column(VARCHAR(14), index=True)
    created_at = Column(DateTime, default=func.now(), index=True)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    ativo = Column(Boolean, default=True, index=True)
    
    def to_dict(self):
        return {
            'id': self.id,
            'nome_do_contato': self.nome_do_contato,
            'primeiro_nome': self.primeiro_nome,
            'razao_social': self.razao_social,
            'nome_da_empresa': self.nome_da_empresa,
            'telefone1': self.telefone1,
            'tel1_f_m': self.tel1_f_m,
            'telefone2': self.telefone2,
            'tel2_f_m': self.tel2_f_m,
            'telefone3': self.telefone3,
            'tel3_f_m': self.tel3_f_m,
            'email1': self.email1,
            'email2': self.email2,
            'cidade': self.cidade,
            'endereco': self.endereco,
            'estado': self.estado,
            'cep': self.cep,
            'cnpj_ou_cpf': self.cnpj_ou_cpf,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'ativo': self.ativo
        }

# Criar tabelas
Base.metadata.create_all(bind=engine)

class ProcessadorPlanilha:
    """Processador seguro de planilhas"""
    
    MAPEAMENTO_CAMPOS = {
        'name': ['nome', 'nome do contato', 'nome_completo', 'name', 'cliente', 'contato', 'pessoa'],
        'company': ['razao social', 'razão social', 'empresa', 'company', 'nome da empresa', 'companhia'],
        'phone': ['telefone', 'phone', 'tel', 'celular', 'fone', 'whatsapp', 'numero'],
        'email': ['email', 'e-mail', 'mail', 'correio'],
        'city': ['cidade', 'city', 'municipio', 'localidade'],
        'address': ['endereco', 'endereço', 'address', 'rua', 'logradouro'],
        'state': ['estado', 'state', 'uf'],
        'cep': ['cep', 'codigo postal', 'postal code', 'zip'],
        'document': ['cpf', 'cnpj', 'documento', 'doc', 'registro']
    }
    
    ESTADOS_BRASIL = {
        'ACRE': 'AC', 'ALAGOAS': 'AL', 'AMAPA': 'AP', 'AMAZONAS': 'AM',
        'BAHIA': 'BA', 'CEARA': 'CE', 'DISTRITO FEDERAL': 'DF', 'ESPIRITO SANTO': 'ES',
        'GOIAS': 'GO', 'MARANHAO': 'MA', 'MATO GROSSO': 'MT', 'MATO GROSSO DO SUL': 'MS',
        'MINAS GERAIS': 'MG', 'PARA': 'PA', 'PARAIBA': 'PB', 'PARANA': 'PR',
        'PERNAMBUCO': 'PE', 'PIAUI': 'PI', 'RIO DE JANEIRO': 'RJ', 'RIO GRANDE DO NORTE': 'RN',
        'RIO GRANDE DO SUL': 'RS', 'RONDONIA': 'RO', 'RORAIMA': 'RR', 'SANTA CATARINA': 'SC',
        'SAO PAULO': 'SP', 'SERGIPE': 'SE', 'TOCANTINS': 'TO'
    }
    
    def __init__(self):
        self.logger = structlog.get_logger()
        self.estatisticas = {
            'total_registros': 0,
            'telefones_validos': 0,
            'emails_validos': 0,
            'ceps_validos': 0,
            'documentos_validos': 0,
            'empresas': 0
        }
    
    def processar_csv_seguro(self, arquivo_path: Path, max_registros: int = 10000) -> List[Dict]:
        """Processa CSV com limites de segurança"""
        self.logger.info("iniciando_processamento", arquivo=str(arquivo_path))
        
        try:
            # Verificar tamanho do arquivo
            if arquivo_path.stat().st_size > MAX_UPLOAD_SIZE:
                raise ValueError("Arquivo muito grande")
            
            # Ler CSV com limites
            df = pd.read_csv(arquivo_path, encoding='utf-8', nrows=max_registros)
            
            if len(df) == 0:
                raise ValueError("Arquivo vazio")
            
            self.estatisticas['total_registros'] = len(df)
            dados_processados = []
            
            for index, row in df.iterrows():
                try:
                    registro = self._processar_registro_seguro(row.to_dict())
                    dados_processados.append(registro)
                    self._atualizar_estatisticas(registro)
                except Exception as e:
                    self.logger.warning("erro_processamento_linha", linha=index, erro=str(e))
                    continue
            
            self.logger.info("processamento_concluido", 
                           total=len(dados_processados), 
                           estatisticas=self.estatisticas)
            
            return dados_processados
            
        except Exception as e:
            self.logger.error("erro_processamento_arquivo", erro=str(e))
            raise
    
    def _processar_registro_seguro(self, registro_bruto: Dict) -> Dict:
        """Processa registro com validação rigorosa"""
        registro = {}
        
        try:
            # Processar nome
            nome = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['name'])
            if nome and self._validar_nome_seguro(nome):
                registro['nome_do_contato'] = self._normalizar_texto(nome)[:255]
                registro['primeiro_nome'] = self._normalizar_texto(nome.split(' ')[0])[:100]
            
            # Processar empresa
            empresa = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['company'])
            if empresa and self._validar_nome_seguro(empresa):
                registro['razao_social'] = self._normalizar_texto(empresa)[:255]
                registro['nome_da_empresa'] = self._normalizar_texto(empresa)[:255]
            
            # Processar telefones
            telefones = self._extrair_telefones_seguro(registro_bruto)
            for i, telefone in enumerate(telefones[:3], 1):
                if self._validar_telefone_seguro(telefone['numero']):
                    registro[f'telefone{i}'] = telefone['numero']
                    registro[f'tel{i}_f_m'] = telefone['tipo']
            
            # Processar emails
            emails = self._extrair_emails_seguro(registro_bruto)
            for i, email in enumerate(emails[:2], 1):
                if self._validar_email_seguro(email):
                    registro[f'email{i}'] = email.lower()[:320]
            
            # Processar endereço
            cidade = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['city'])
            if cidade and self._validar_nome_seguro(cidade):
                registro['cidade'] = self._normalizar_texto(cidade)[:100]
            
            endereco = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['address'])
            if endereco and len(endereco.strip()) > 0:
                registro['endereco'] = bleach.clean(endereco.strip(), tags=[], strip=True)[:500]
            
            estado = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['state'])
            estado_normalizado = self._normalizar_estado(estado)
            if estado_normalizado:
                registro['estado'] = estado_normalizado
            
            # Processar CEP
            cep = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['cep'])
            cep_limpo = self._processar_cep_seguro(cep)
            if cep_limpo:
                registro['cep'] = cep_limpo
            
            # Processar documento
            doc = self._buscar_valor_seguro(registro_bruto, self.MAPEAMENTO_CAMPOS['document'])
            doc_limpo = self._processar_documento_seguro(doc)
            if doc_limpo:
                registro['cnpj_ou_cpf'] = doc_limpo
            
        except Exception as e:
            self.logger.error("erro_processamento_registro", erro=str(e))
            
        return registro
    
    def _buscar_valor_seguro(self, registro: Dict, campos_possiveis: List[str]) -> Optional[str]:
        """Busca valor com sanitização"""
        for campo_original in registro.keys():
            # Sanitizar nome do campo
            campo_original_limpo = bleach.clean(str(campo_original), tags=[], strip=True)
            
            for campo_busca in campos_possiveis:
                if campo_busca.lower() in campo_original_limpo.lower():
                    valor = registro[campo_original]
                    if valor and str(valor).strip() and not self._valor_invalido(str(valor)):
                        # Sanitizar valor
                        return bleach.clean(str(valor).strip(), tags=[], strip=True)
        return None
    
    def _validar_nome_seguro(self, nome: str) -> bool:
        """Validação rigorosa de nomes"""
        if not nome or len(nome) < 2 or len(nome) > 255:
            return False
        
        # Verificar padrões maliciosos
        padroes_maliciosos = [
            r'<[^>]*>',  # HTML tags
            r'javascript:',  # JavaScript
            r'vbscript:',  # VBScript
            r'on\w+\s*=',  # Event handlers
            r'expression\s*\(',  # CSS expressions
        ]
        
        for padrao in padroes_maliciosos:
            if re.search(padrao, nome, re.IGNORECASE):
                return False
        
        if re.match(r'^\d+$', nome):
            return False
            
        return True
    
    def _normalizar_texto(self, texto: str) -> str:
        """Normaliza texto com segurança"""
        if not texto:
            return ""
        
        # Sanitizar
        texto = bleach.clean(texto.strip(), tags=[], strip=True)
        
        # Capitalizar palavras
        return ' '.join(word.capitalize() for word in texto.split() if word and len(word) > 0)
    
    def _validar_telefone_seguro(self, telefone: str) -> bool:
        """Validação segura de telefone"""
        return telefone and len(telefone) == 11 and telefone.isdigit()
    
    def _validar_email_seguro(self, email: str) -> bool:
        """Validação rigorosa de email"""
        if not email or len(email) > 320:
            return False
        
        # Pattern mais restritivo
        pattern = r'^[a-zA-Z0-9]([a-zA-Z0-9._-])*[a-zA-Z0-9]@[a-zA-Z0-9]([a-zA-Z0-9.-])*[a-zA-Z0-9]\.[a-zA-Z]{2,}$'
        
        if not re.match(pattern, email):
            return False
        
        # Verificar domínios suspeitos
        dominios_suspeitos = ['temp-mail.org', '10minutemail.com', 'guerrillamail.com']
        dominio = email.split('@')[1].lower()
        
        return dominio not in dominios_suspeitos
    
    def _extrair_telefones_seguro(self, registro: Dict) -> List[Dict]:
        """Extração segura de telefones"""
        telefones = []
        for campo, valor in registro.items():
            if any(tel in str(campo).lower() for tel in self.MAPEAMENTO_CAMPOS['phone']):
                if valor and str(valor).strip():
                    # Extrair apenas números
                    numeros = re.findall(r'\d+', str(valor))
                    for num in numeros[:3]:  # Máximo 3 telefones
                        tel_limpo = self._limpar_telefone_seguro(num)
                        if tel_limpo:
                            telefones.append({
                                'numero': tel_limpo,
                                'tipo': 'M' if len(tel_limpo) == 11 and tel_limpo[2] == '9' else 'F'
                            })
        return telefones
    
    def _extrair_emails_seguro(self, registro: Dict) -> List[str]:
        """Extração segura de emails"""
        emails = []
        for campo, valor in registro.items():
            if any(email in str(campo).lower() for email in self.MAPEAMENTO_CAMPOS['email']):
                if valor and str(valor).strip():
                    # Pattern mais restritivo para extração
                    emails_encontrados = re.findall(
                        r'\b[a-zA-Z0-9]([a-zA-Z0-9._-])*[a-zA-Z0-9]@[a-zA-Z0-9]([a-zA-Z0-9.-])*[a-zA-Z0-9]\.[a-zA-Z]{2,}\b', 
                        str(valor)
                    )
                    emails.extend(emails_encontrados[:2])  # Máximo 2 emails
        return list(set(emails))
    
    def _limpar_telefone_seguro(self, telefone: str) -> Optional[str]:
        """Limpeza segura de telefone"""
        if not telefone:
            return None
            
        digitos = re.sub(r'\D', '', str(telefone))
        
        # Remover código país se presente
        if len(digitos) > 11 and digitos.startswith('55'):
            digitos = digitos[2:]
        
        # Adicionar 9º dígito para celulares
        if len(digitos) == 10:
            digitos = digitos[:2] + '9' + digitos[2:]
        
        return digitos if len(digitos) == 11 else None
    
    def _normalizar_estado(self, estado: str) -> Optional[str]:
        """Normalização segura de estado"""
        if not estado:
            return None
        
        estado_upper = bleach.clean(estado.strip().upper(), tags=[], strip=True)
        
        if len(estado_upper) == 2 and estado_upper.isalpha():
            return estado_upper
        
        return self.ESTADOS_BRASIL.get(estado_upper)
    
    def _processar_cep_seguro(self, cep: str) -> Optional[str]:
        """Processamento seguro de CEP"""
        if not cep:
            return None
        
        digitos = re.sub(r'\D', '', str(cep))
        return digitos if len(digitos) == 8 else None
    
    def _processar_documento_seguro(self, doc: str) -> Optional[str]:
        """Processamento seguro de documento"""
        if not doc:
            return None
        
        digitos = re.sub(r'\D', '', str(doc))
        return digitos if len(digitos) in [11, 14] else None
    
    def _valor_invalido(self, valor: str) -> bool:
        """Verifica valores inválidos"""
        valor_limpo = str(valor).strip().lower()
        invalidos = ['null', 'na', 'n/a', 'undefined', 'none', '', '0', '.', 'x', 'xx', 'xxx']
        return valor_limpo in invalidos or re.match(r'^[x.0-]+$', valor_limpo)
    
    def _atualizar_estatisticas(self, registro: Dict):
        """Atualiza estatísticas do processamento"""
        if registro.get('telefone1'):
            self.estatisticas['telefones_validos'] += 1
        if registro.get('email1'):
            self.estatisticas['emails_validos'] += 1
        if registro.get('cep'):
            self.estatisticas['ceps_validos'] += 1
        if registro.get('cnpj_ou_cpf'):
            self.estatisticas['documentos_validos'] += 1
        if registro.get('razao_social'):
            self.estatisticas['empresas'] += 1

class GerenciadorContatos:
    """Gerenciador seguro de contatos"""
    
    def __init__(self):
        self.logger = structlog.get_logger()
        self.processador = ProcessadorPlanilha()
    
    def importar_csv_seguro(self, arquivo_path: Path) -> Dict:
        """Importação segura de CSV"""
        try:
            with get_db_session() as db:
                dados = self.processador.processar_csv_seguro(arquivo_path)
                contatos_criados = 0
                erros = []
                
                for i, dados_contato in enumerate(dados):
                    try:
                        # Validar com Pydantic
                        contato_validado = ContatoBase(**dados_contato)
                        
                        contato = Contato(**contato_validado.dict(exclude_none=True))
                        db.add(contato)
                        contatos_criados += 1
                        
                        # Commit a cada 100 registros para evitar transações muito longas
                        if i % 100 == 0:
                            db.commit()
                            
                    except Exception as e:
                        erros.append(f"Linha {i+2}: {str(e)}")
                        if len(erros) > 100:  # Limitar número de erros reportados
                            break
                
                db.commit()
                
                return {
                    'sucesso': contatos_criados,
                    'erros': erros,
                    'estatisticas': self.processador.estatisticas
                }
                
        except Exception as e:
            self.logger.error("erro_importacao", erro=str(e))
            raise Exception(f"Erro na importação: {str(e)}")
    
    def buscar_contatos_seguro(self, db: Session, **filtros) -> List[Contato]:
        """Busca segura de contatos com prevenção de SQL injection"""
        try:
            query = db.query(Contato).filter(Contato.ativo == True)
            
            # Usar parâmetros seguros para prevenir SQL injection
            if filtros.get('nome'):
                nome = bleach.clean(str(filtros['nome'])[:100], tags=[], strip=True)
                query = query.filter(Contato.nome_do_contato.ilike(func.concat('%', nome, '%')))
            
            if filtros.get('empresa'):
                empresa = bleach.clean(str(filtros['empresa'])[:100], tags=[], strip=True)
                query = query.filter(Contato.razao_social.ilike(func.concat('%', empresa, '%')))
            
            if filtros.get('cidade'):
                cidade = bleach.clean(str(filtros['cidade'])[:50], tags=[], strip=True)
                query = query.filter(Contato.cidade.ilike(func.concat('%', cidade, '%')))
            
            if filtros.get('estado'):
                estado = str(filtros['estado']).upper()[:2]
                if re.match(r'^[A-Z]{2}$', estado):
                    query = query.filter(Contato.estado == estado)
            
            if filtros.get('telefone'):
                tel = re.sub(r'\D', '', str(filtros['telefone']))[:15]
                if tel:
                    query = query.filter(or_(
                        Contato.telefone1.like(func.concat('%', tel, '%')),
                        Contato.telefone2.like(func.concat('%', tel, '%')),
                        Contato.telefone3.like(func.concat('%', tel, '%'))
                    ))
            
            if filtros.get('email'):
                email = bleach.clean(str(filtros['email'])[:50], tags=[], strip=True)
                query = query.filter(or_(
                    Contato.email1.ilike(func.concat('%', email, '%')),
                    Contato.email2.ilike(func.concat('%', email, '%'))
                ))
            
            # Limitar número de resultados para prevenir DoS
            limite = min(int(filtros.get('limit', 1000)), 5000)
            
            return query.limit(limite).all()
            
        except Exception as e:
            self.logger.error("erro_busca", erro=str(e))
            raise
    
    def obter_estatisticas_seguras(self, db: Session) -> Dict:
        """Estatísticas com cache e limitação"""
        try:
            # Em produção, implementar cache Redis aqui
            
            total = db.query(func.count(Contato.id)).filter(Contato.ativo == True).scalar()
            
            com_telefone = db.query(func.count(Contato.id)).filter(
                Contato.ativo == True,
                Contato.telefone1.isnot(None)
            ).scalar()
            
            com_email = db.query(func.count(Contato.id)).filter(
                Contato.ativo == True,
                Contato.email1.isnot(None)
            ).scalar()
            
            empresas = db.query(func.count(Contato.id)).filter(
                Contato.ativo == True,
                Contato.razao_social.isnot(None)
            ).scalar()
            
            # Top 10 estados apenas
            por_estado = dict(db.query(
                Contato.estado, 
                func.count(Contato.id)
            ).filter(
                Contato.ativo == True,
                Contato.estado.isnot(None)
            ).group_by(Contato.estado).limit(10).all())
            
            return {
                'total_contatos