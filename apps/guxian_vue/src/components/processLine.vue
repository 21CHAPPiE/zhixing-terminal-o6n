<template>
  <div ref="chart" :style="{height, width}" />
</template>

<script>
import { debounce } from '@/utils/visual'
import resize from "@/utils/resize";

export default {
  name: "processLine",
  props: {
    chartLoading:{
      type: Boolean,
      default: false
    },
    chartData:{
      type: Object,
      require: true
    },
    className: {
      type: String,
      default: 'chart'
    },
    width: {
      type: String,
      default: '100%'
    },
    height: {
      type: String,
      default: '450px'
    },
    item: {
      type: String,
      default: 'AVQ'
    }
  },
  data() {
    return {
      chart: null
    }
  },

  mounted() {
    this.__resizeHandler = debounce(() => {
      if (this.chart) {
        this.chart.resize()
      }
    }, 100)
    window.addEventListener('resize', this.__resizeHandler)
  },
  beforeDestroy() {
    if (!this.chart) {
      return
    }
    window.removeEventListener('resize', this.__resizeHandler)
    this.chart.dispose()
    this.chart = null
  },
  methods: {
    initChart() {
      this.chart = this.$echarts.init(this.$refs.chart)
      this.setOptions()
    },
    setOptions() {

      const dataZoom = []
      if (this.chartData.predict.length > 500) {
        dataZoom.push({start: 0, end: 10, minValueSpan : 25})
        dataZoom.push({start: 0, end: 10, type : 'inside'})
      }
      let option;
      if (this.chartData.time.length <= 5) {
        option = {
          title: {
            left: 'center',
            text: '模型预测-实测对比图',
            textStyle:{
              //文字颜色
              color:'#ccc',
              //字体风格,'normal','italic','oblique'
              fontStyle:'normal',
              //字体粗细 'normal','bold','bolder','lighter',100 | 200 | 300 | 400...
              fontWeight:'bold',
              //字体系列
              fontFamily:'sans-serif',
              //字体大小
              fontSize:18
            }
          },
          tooltip: {
            trigger: 'axis',
            axisPointer: {
              type: 'cross',
              crossStyle: {
                color: 'rgb(6,161,250)'
              },
              label: {
                backgroundColor: 'rgb(6,161,250)'
              }

            }
          },
          toolbox: {
            feature: {
              dataView: {show: true, readOnly: false},
              magicType: {show: true, type: ['line', 'bar']},
              restore: {show: true},
              saveAsImage: {show: true}
            }
          },
          legend: {
            data: ['实测数据', '预测数据'],
            top: 50,
            right: 150,
          },
          xAxis: [
            {
              type: 'category',
              data: this.chartData.time,
              splitLine: {
                show: false
              },
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#000000'
                }
              }
            },
        ],
          yAxis: [
            {
              name: '流量(m^3/s)',
              type: 'value',
              boundaryGap: [0, '100%'],
              splitLine: {
                show: false
              },
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#000000'
                }
              }
            },
            {
              name: '径流总量(百万m^3)',
              type: 'value',
              boundaryGap: [0, '100%'],
              splitLine: {
                show: false
              },
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#000000'
                }
              }
            }
          ],
          series: [
            {
              name: '实测数据',
              type: 'bar',
              barWidth : 30,
              yAxisIndex: this.item === 'DSW' ? 1 : 0,
              itemStyle: {
                color: 'rgb(6,161,250)'
              },
              data: this.chartData.actual
            },
            {
              name: '预测数据',
              type: 'bar',
              barWidth : 30,
              yAxisIndex: this.item === 'DSW' ? 1 : 0,
              itemStyle: {
                color: 'rgba(0, 229, 255, 0.7)'
              },
              data: this.chartData.predict.map(e=>e.toFixed(0))
            }
          ]
        };
      } else {
        option = {
          tooltip: {
            trigger: 'axis',
            position: function (pt) {
              return [pt[0], '10%'];
            },
            axisPointer: {
              type: 'cross',
              crossStyle: {
                color: 'rgb(6,161,250)'
              },
              label: {
                backgroundColor: 'rgb(6,161,250)'
              }

            }
          },
          legend: {
            data: ['实测数据', '预测数据'],
            top: 50,
            right: 150,
            textStyle:{
              color:"#fff"
            }

          },
          title: {
            left: 'center',
            text: '模型预测-实测对比图',
            textStyle:{
              //文字颜色
              color:'#ccc',
              //字体风格,'normal','italic','oblique'
              fontStyle:'normal',
              //字体粗细 'normal','bold','bolder','lighter',100 | 200 | 300 | 400...
              fontWeight:'bold',
              //字体系列
              fontFamily:'sans-serif',
              //字体大小
              fontSize:18
            }
          },
          toolbox: {
            feature: {
              dataZoom: {
                yAxisIndex: 'none'
              },
              dataView: {show: true, readOnly: false},
              magicType: {show: true, type: ['line', 'bar']},
              restore: {show: true},
              saveAsImage: {show: true}
            }
          },
          xAxis: [
            {
              type: 'category',
              data: this.chartData.time,
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#4682B4'
                }
              }
            }
          ],
          yAxis: [
            {
              name: '流量(m3/s)',
              type: 'value',
              boundaryGap: [0, '100%'],
              splitLine: {
                show: false
              },
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#4682B4'
                }
              }
            },
            {
              name: '径流总量(百万m3)',
              type: 'value',
              boundaryGap: [0, '100%'],
              splitLine: {
                show: false
              },
              axisLine: {
                show: true,
                lineStyle: {
                  color: '#4682B4'
                }
              }
            }
          ],
          dataZoom: dataZoom,
          series: [
            {
              name: '实测数据',
              type: 'line',
              symbol: 'none',
              sampling: 'lttb',
              yAxisIndex: this.item === 'DSW' ? 1 : 0,
              itemStyle: {
                color: 'rgb(6,161,250)'
              },
              areaStyle: {
                color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{
                  offset: 0,
                  color: 'rgb(6,161,250)'
                }, {
                  offset: 1,
                  color: 'rgb(6,161,250)'
                }])
              },
              data: this.chartData.actual
            },
            {
              name: '预测数据',
              type: 'line',
              symbol: 'none',
              sampling: 'lttb',
              yAxisIndex: this.item === 'DSW' ? 1 : 0,
              itemStyle: {
                color: 'rgba(0, 229, 255, 0.7)'
              },
              areaStyle: {
                color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{
                  offset: 0,
                  color: 'rgba(0, 229, 255, 0.7)'
                }, {
                  offset: 1,
                  color: 'rgba(0, 229, 255, 0.7)'
                }])
              },
              data: this.chartData.predict.map(e=>e.toFixed(0))
            }
          ]
        };
      }
      this.chart.setOption(option, true);
    }
  },
  watch: {
    chartData() {
      this.setOptions()
    },
    chartLoading(val) {
      if (!this.chart) return
      if (val) {
        this.chart.showLoading({
          text: '正在加载数据...'
        });
      } else {
        this.chart.hideLoading();
      }
    }
  }
}
</script>

<style scoped>

</style>
