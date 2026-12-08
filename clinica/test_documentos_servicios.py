"""Documentos alfanuméricos en búsquedas y nuevas copias compartidas."""

import uuid

from django.test import SimpleTestCase, TestCase

from core.models import Empresa
from facturacion.models import Cliente

from .busqueda_pacientes import filtro_identidad_paciente
from .models import Paciente
from .services_pacientes import (
    _tipo_documento_para_paciente_nuevo,
    asegurar_paciente_desde_cliente,
    propagar_tipo_documento_paciente,
)


class ConsultasDocumentoPacienteTests(SimpleTestCase):
    def test_nombres_y_formatos_ambiguos_conservan_la_busqueda_por_nombre(self):
        for consulta in (None, "", "Marina", "MARINA HUNG", "AB;123", "１２３", "ABC-DEF"):
            with self.subTest(consulta=consulta):
                self.assertIsNone(filtro_identidad_paciente(consulta))


class DocumentosServiciosPacienteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresas = [Empresa.objects.create(
            nombre=f"Documentos QA {indice}", slug=slug, rtn=f"DOC-QA-{indice}", tipo_solucion="clinica",
        ) for indice, slug in enumerate(("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"), 1)]

    def paciente(self, empresa, documento, tipo="pasaporte", **otros):
        return Paciente.objects.create(
            empresa=empresa, expediente_codigo=f"QA-{documento}", identidad=documento,
            tipo_id=tipo, nombre=f"Paciente QA {documento}", **otros,
        )

    def cliente_sin_senales(self, empresa, documento, perfil=None):
        cliente = Cliente(
            empresa=empresa, nombre=f"Paciente QA {documento}", rtn=documento,
            perfil_compartido_id=perfil or uuid.uuid4(),
        )
        # Las pruebas del origen pendiente de enlazar necesitan conservar
        # precisamente ese instante anterior al segundo receptor post_save.
        Cliente.objects.bulk_create([cliente])
        return cliente

    def test_busqueda_documento_es_exacta_sin_case_y_sigue_aislada_por_empresa(self):
        origen = self.paciente(self.empresas[0], "AB-12 34")
        self.paciente(self.empresas[1], "ab1234")
        self.paciente(self.empresas[0], "AB12345")
        for consulta in ("ab1234", "Ab-12 34", "AB 1234"):
            with self.subTest(consulta=consulta):
                coincidencias = list(Paciente.objects.filter(
                    filtro_identidad_paciente(consulta), empresa=self.empresas[0],
                ).values_list("pk", flat=True))
                self.assertEqual(coincidencias, [origen.pk])
        self.assertFalse(Paciente.objects.filter(
            filtro_identidad_paciente("1234"), empresa=self.empresas[0],
        ).exists())
        con_separadores = self.paciente(self.empresas[0], "ID.00_12/3", tipo="otro")
        self.assertEqual(list(Paciente.objects.filter(
            filtro_identidad_paciente("id.00_12/3"), empresa=self.empresas[0],
        ).values_list("pk", flat=True)), [con_separadores.pk])

    def test_senales_copian_tipo_explicito_antes_de_enlazar_el_cliente_original(self):
        @propagar_tipo_documento_paciente
        def crear_cliente(paciente):
            return Cliente.objects.create(
                empresa=paciente.empresa, nombre=paciente.nombre, rtn=paciente.identidad,
            )

        for tipo, documento in (("pasaporte", "PA9901"), ("residente", "RS9911")):
            with self.subTest(tipo=tipo):
                origen = self.paciente(self.empresas[0], documento, tipo)
                self.assertIsNone(origen.cliente_id)
                cliente = crear_cliente(origen)
                copias = Paciente.objects.filter(cliente__perfil_compartido_id=cliente.perfil_compartido_id)
                self.assertEqual(copias.count(), 4)
                self.assertEqual(set(copias.values_list("tipo_id", flat=True)), {tipo})
                self.assertEqual(set(copias.values_list("identidad", flat=True)), {documento})
                origen.refresh_from_db()
                self.assertEqual(origen.cliente_id, cliente.pk)

    def test_fuente_enlazada_al_mismo_perfil_permita_copiar_sin_contexto(self):
        fuente = self.cliente_sin_senales(self.empresas[0], "PA9902")
        self.paciente(self.empresas[0], "PA9902", cliente=fuente)
        destino = self.cliente_sin_senales(self.empresas[1], "PA9902", fuente.perfil_compartido_id)
        paciente, creado = asegurar_paciente_desde_cliente(destino)
        self.assertTrue(creado)
        self.assertEqual(paciente.tipo_id, "pasaporte")

    def test_sin_fuente_o_con_tipos_ambiguos_no_infiere_tipo_por_las_letras(self):
        sin_origen = self.cliente_sin_senales(self.empresas[0], "ZZ9903")
        paciente, creado = asegurar_paciente_desde_cliente(sin_origen)
        self.assertTrue(creado)
        self.assertEqual(paciente.tipo_id, "dni")
        perfil = uuid.uuid4()
        for empresa, tipo in ((self.empresas[0], "pasaporte"), (self.empresas[2], "otro")):
            cliente = self.cliente_sin_senales(empresa, "ZZ9904", perfil)
            self.paciente(empresa, "ZZ9904", tipo, cliente=cliente)
        destino = self.cliente_sin_senales(self.empresas[1], "ZZ9904", perfil)
        paciente, creado = asegurar_paciente_desde_cliente(destino)
        self.assertTrue(creado)
        self.assertEqual(paciente.tipo_id, "dni")
        self.assertEqual(set(Paciente.objects.filter(
            empresa_id__in=[self.empresas[0].pk, self.empresas[2].pk], identidad="ZZ9904",
        ).values_list("tipo_id", flat=True)), {"pasaporte", "otro"})

    def test_no_reinterpreta_tipo_de_pacientes_existentes(self):
        origen = self.paciente(self.empresas[0], "PA9905")
        fuente = self.cliente_sin_senales(self.empresas[0], "PA9905")
        destino = self.cliente_sin_senales(self.empresas[1], "PA9905", fuente.perfil_compartido_id)
        anterior = self.paciente(self.empresas[1], "PA9905", "otro", cliente=destino)

        @propagar_tipo_documento_paciente
        def sincronizar(paciente):
            return asegurar_paciente_desde_cliente(destino)

        actualizado, creado = sincronizar(origen)
        self.assertFalse(creado)
        self.assertEqual(actualizado.pk, anterior.pk)
        self.assertEqual(actualizado.tipo_id, "otro")

    def test_contexto_no_se_filtra_entre_perfiles_y_se_restaura_tras_excepciones(self):
        origen = self.paciente(self.empresas[0], "PA9906")
        otro = self.paciente(self.empresas[2], "RS9907", "otro")
        fuente = self.cliente_sin_senales(self.empresas[0], "PA9906")
        destino = self.cliente_sin_senales(self.empresas[1], "PA9906", fuente.perfil_compartido_id)
        otra_fuente = self.cliente_sin_senales(self.empresas[2], "RS9907")
        otro_destino = self.cliente_sin_senales(self.empresas[3], "RS9907", otra_fuente.perfil_compartido_id)
        perfil_ajeno = self.cliente_sin_senales(self.empresas[2], "PA9906")

        @propagar_tipo_documento_paciente
        def interior(paciente):
            self.assertEqual(_tipo_documento_para_paciente_nuevo(otro_destino, "RS9907"), "otro")
            raise RuntimeError("Fallo interno sintético")

        @propagar_tipo_documento_paciente
        def exterior(paciente):
            self.assertEqual(_tipo_documento_para_paciente_nuevo(destino, "PA9906"), "pasaporte")
            self.assertEqual(_tipo_documento_para_paciente_nuevo(perfil_ajeno, "PA9906"), "dni")
            with self.assertRaises(RuntimeError):
                interior(otro)
            self.assertEqual(_tipo_documento_para_paciente_nuevo(destino, "PA9906"), "pasaporte")
            raise RuntimeError("Fallo externo sintético")

        with self.assertRaises(RuntimeError):
            exterior(origen)
        self.assertEqual(_tipo_documento_para_paciente_nuevo(destino, "PA9906"), "dni")
        self.assertEqual(_tipo_documento_para_paciente_nuevo(otro_destino, "RS9907"), "dni")
