"""OmniGibson environment with optional per-link physics materials."""
import omnigibson as og


class WorkstationEnvironment(og.Environment):
    def _load_robots(self):
        # In 3.9.1 USDObject's material builder lacks a USD edit boundary.
        # Mesh binding already supplies its own, so material definition is scoped separately.
        import omnigibson.lazy as lazy
        configs = self.robots_config
        materials = [cfg.pop("link_physics_materials", None) for cfg in configs]
        try:
            super()._load_robots()
        finally:
            for cfg, links in zip(configs, materials):
                if links:
                    cfg["link_physics_materials"] = links
        for cfg, links in zip(configs, materials):
            robot = self.scene.object_registry("name", cfg["name"])
            for link_name, properties in (links or {}).items():
                name = link_name + "_physics_mat"
                with og.sim.editing_usd():
                    mat = lazy.isaacsim.core.api.materials.physics_material.PhysicsMaterial(
                        prim_path=f"{robot.prim_path}/Looks/{name}", name=name, **properties)
                for mesh in robot.links[link_name].collision_meshes.values():
                    mesh.apply_physics_material(mat)
