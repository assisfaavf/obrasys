from django.db import models


class StockLocationType(models.TextChoices):
    CENTRAL = "CENTRAL", "Central"
    PROJECT = "PROJECT", "Obra"


class StockMovementType(models.TextChoices):
    IN = "IN", "Entrada"
    OUT = "OUT", "Saida"
    ADJUST_POSITIVE = "ADJUST_POSITIVE", "Ajuste positivo"
    ADJUST_NEGATIVE = "ADJUST_NEGATIVE", "Ajuste negativo"
    TRANSFER = "TRANSFER", "Transferencia"
    INITIAL_IN = "ENTRADA_INICIAL", "Entrada inicial"
    PURCHASE_IN = "PURCHASE_IN", "Entrada de compra"
    MEASUREMENT_OUT = "MEASUREMENT_OUT", "Saida de medicao"
    MEASUREMENT_OUT_REVERSAL = "MEASUREMENT_OUT_REVERSAL", "Estorno de saida de medicao"


class MeasurementMaterialStatus(models.TextChoices):
    PENDING = "PENDING", "Pendente"
    APPLIED = "APPLIED", "Baixado"
    PARTIAL = "PARTIAL", "Parcial"
    PENDING_STOCK = "PENDING_STOCK", "Pendente de estoque"
    REVERSED = "REVERSED", "Estornado"


class MeasurementStockConsumptionType(models.TextChoices):
    OUT = "OUT", "Saida"
    REVERSAL = "REVERSAL", "Estorno"


class MeasurementStockConsumptionStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Ativo"
    PENDING_STOCK = "PENDING_STOCK", "Pendente de estoque"
    PARTIAL = "PARTIAL", "Parcial"
    REVERSED = "REVERSED", "Estornado"
    CANCELLED = "CANCELLED", "Cancelado"


class MeasurementStockAction(models.TextChoices):
    CONSUME = "OUT", "Consumir"
    RECEIVE = "IN", "Dar entrada"
    IGNORE = "IGNORE", "Sem movimentação"


class InitialStockImportStatus(models.TextChoices):
    DRAFT = "DRAFT", "Rascunho"
    PENDING_REVIEW = "PENDING_REVIEW", "Pendente de conferencia"
    CONFIRMED = "CONFIRMED", "Confirmado"
    CANCELLED = "CANCELLED", "Cancelado"
    ERROR = "ERROR", "Com erros"


class InitialStockImportItemStatus(models.TextChoices):
    PENDING = "PENDING", "Pendente"
    NEW_MATERIAL = "NEW_MATERIAL", "Novo material"
    EXISTING_MATERIAL = "EXISTING_MATERIAL", "Material existente"
    UPDATE_MATERIAL = "UPDATE_MATERIAL", "Atualizar material"
    ERROR = "ERROR", "Erro"
    IGNORED = "IGNORED", "Ignorado"
    CONFIRMED = "CONFIRMED", "Confirmado"


class StockImportStatus(models.TextChoices):
    DRAFT = "DRAFT", "Rascunho"
    PENDING_REVIEW = "PENDING_REVIEW", "Pendente de conferencia"
    CONFIRMED = "CONFIRMED", "Confirmado"
    CANCELLED = "CANCELLED", "Cancelado"
    ERROR = "ERROR", "Com erros"


class StockImportItemStatus(models.TextChoices):
    OK = "OK", "OK"
    PENDING_MATERIAL = "PENDING_MATERIAL", "Pendente de material"
    PENDING_UNIT = "PENDING_UNIT", "Pendente de unidade"
    PENDING_QUANTITY = "PENDING_QUANTITY", "Pendente de quantidade"
    ERROR = "ERROR", "Erro"
    IGNORED = "IGNORED", "Ignorado"
    CONFIRMED = "CONFIRMED", "Confirmado"


class StockTransferImportStatus(models.TextChoices):
    DRAFT = "DRAFT", "Rascunho"
    PENDING_REVIEW = "PENDING_REVIEW", "Pendente de conferencia"
    CONFIRMED = "CONFIRMED", "Confirmado"
    CANCELLED = "CANCELLED", "Cancelado"
    ERROR = "ERROR", "Com erros"


class StockTransferImportItemStatus(models.TextChoices):
    PENDING = "PENDING", "Pendente"
    OK = "OK", "OK"
    PENDING_MATERIAL = "PENDING_MATERIAL", "Pendente de material"
    PENDING_QUANTITY = "PENDING_QUANTITY", "Pendente de quantidade"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK", "Saldo insuficiente"
    IGNORED = "IGNORED", "Ignorado"
    CONFIRMED = "CONFIRMED", "Confirmado"
    ERROR = "ERROR", "Erro"


class MaterialRequestStatus(models.TextChoices):
    DRAFT = "DRAFT", "Rascunho"
    IN_REVIEW = "IN_REVIEW", "Em analise"
    APPROVED = "APPROVED", "Aprovada"
    PARTIALLY_FULFILLED = "PARTIALLY_FULFILLED", "Parcialmente atendida"
    FULFILLED = "FULFILLED", "Atendida"
    CANCELLED = "CANCELLED", "Cancelada"


class MaterialRequestItemStatus(models.TextChoices):
    PENDING = "PENDING", "Pendente"
    AVAILABLE_ON_PROJECT = "AVAILABLE_ON_PROJECT", "Disponivel na obra"
    TRANSFER_SUGGESTED = "TRANSFER_SUGGESTED", "Transferencia sugerida"
    PURCHASE_SUGGESTED = "PURCHASE_SUGGESTED", "Compra sugerida"
    MIXED = "MIXED", "Misto"
    TRANSFER_GENERATED = "TRANSFER_GENERATED", "Transferencia gerada"
    PURCHASE_GENERATED = "PURCHASE_GENERATED", "Compra gerada"
    TRANSFER_PURCHASE_GENERATED = "TRANSFER_PURCHASE_GENERATED", "Transferencia e compra geradas"
    FULFILLED = "FULFILLED", "Atendido"
    CANCELLED = "CANCELLED", "Cancelado"


class PurchaseRequestStatus(models.TextChoices):
    DRAFT = "DRAFT", "Rascunho"
    GENERATED = "GENERATED", "Gerado"
    QUOTING = "QUOTING", "Em cotacao"
    PURCHASED = "PURCHASED", "Comprado"
    CANCELLED = "CANCELLED", "Cancelado"


class PurchaseRequestItemStatus(models.TextChoices):
    PENDING = "PENDING", "Pendente"
    QUOTED = "QUOTED", "Cotado"
    PURCHASED = "PURCHASED", "Comprado"
    CANCELLED = "CANCELLED", "Cancelado"
