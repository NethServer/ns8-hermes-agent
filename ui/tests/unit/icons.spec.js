const Vue = require("vue");

describe("Carbon icons in the NS8 admin UI", () => {
  test.each(["add", "settings", "overflow-menu--vertical"])(
    "%s renders with its SVG dimensions and geometry",
    (name) => {
      const iconModule = require(`@carbon/icons-vue/lib/${name}/20`);
      const icon = iconModule.default || iconModule;
      const instance = new Vue({ render: (h) => h(icon) });
      const svg = instance._render();

      expect(svg.tag).toBe("svg");
      expect(svg.data.attrs).toMatchObject({ width: 20, height: 20 });
      expect(svg.data.attrs.viewBox).toBeTruthy();
      expect(svg.children.some(({ data }) => data?.attrs)).toBe(true);
      instance.$destroy();
    },
  );
});
