"""Lee el token del QR desde la base de datos.

HU-AD-06: la API ya no lo devuelve en ninguna respuesta JSON; en una computadora real se
obtiene escaneando la etiqueta.
"""

from sqlalchemy import select

from app.infrastructure.db.models import Equipo
from app.infrastructure.db.session import SessionLocal


async def qr_de(equipo_id: int) -> str:
    async with SessionLocal() as session:
        return (
            await session.execute(select(Equipo.qr_token).where(Equipo.id == equipo_id))
        ).scalar_one()
